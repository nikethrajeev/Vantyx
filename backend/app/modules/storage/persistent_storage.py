"""VANTYX Persistent Storage Service.

Provides zero-cost persistent artifact storage for rendered MP4 shorts and thumbnails
across ephemeral compute runners (GitHub Actions) and sleeping backend instances
(Render Free web service).

Supported Providers (zero external pip dependencies — pure Python stdlib):
1. Backblaze B2 S3-compatible API ('b2' / 's3'): 10 GB free storage, NO credit card required for private buckets.
2. Supabase Storage REST API ('supabase'): 1 GB free storage, 5 GB egress/mo, NO credit card required.
3. Cloudflare R2 S3-compatible API ('r2'): 10 GB free storage, $0 egress (requires card on file at Cloudflare).
4. Local disk fallback ('local'): Development and testing only (ephemeral on Render Free).
"""

import asyncio
import hashlib
import hmac
import json
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

from app.core.config import settings
from app.core.logging import logger
from app.db.models.production import RenderJob


class PersistentStorageError(RuntimeError):
    """Raised when persistent object storage is required or fails during upload/retrieval."""
    pass


def _infer_s3_region(endpoint_url: str, configured_region: str = "") -> str:
    """Resolve S3 signing region, supporting Backblaze B2 endpoints automatically."""
    if configured_region and configured_region.strip():
        return configured_region.strip()
    # Backblaze B2 S3-compatible endpoints follow: https://s3.<region>.backblazeb2.com
    m = re.search(r"s3\.([a-z0-9-]+)\.backblazeb2\.com", endpoint_url or "", re.IGNORECASE)
    if m:
        return m.group(1)
    # Standard AWS S3 endpoints follow: https://s3.<region>.amazonaws.com
    m_aws = re.search(r"s3\.([a-z0-9-]+)\.amazonaws\.com", endpoint_url or "", re.IGNORECASE)
    if m_aws:
        return m_aws.group(1)
    return "auto"


class AwsSigV4Client:
    """Lightweight pure standard library AWS SigV4 client for B2 / S3 / R2 storage."""

    def __init__(
        self,
        endpoint_url: str,
        bucket_name: str,
        access_key: str,
        secret_key: str,
        region: str = "auto",
    ) -> None:
        self.endpoint_url = endpoint_url.rstrip("/")
        self.bucket_name = bucket_name
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = _infer_s3_region(self.endpoint_url, region)

    def _sign(self, key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    def _get_signature_key(self, date_stamp: str) -> bytes:
        k_date = self._sign(("AWS4" + self.secret_key).encode("utf-8"), date_stamp)
        k_region = self._sign(k_date, self.region)
        k_service = self._sign(k_region, "s3")
        return self._sign(k_service, "aws4_request")

    def _build_signed_request(
        self,
        method: str,
        key: str,
        payload: bytes = b"",
        content_type: Optional[str] = None,
    ) -> Tuple[urllib.request.Request, str]:
        clean_key = key.lstrip("/")
        parsed_endpoint = urllib.parse.urlparse(self.endpoint_url)
        host = parsed_endpoint.netloc
        canonical_uri = f"/{self.bucket_name}/{urllib.parse.quote(clean_key, safe='-_.~/')}"
        full_url = f"{self.endpoint_url}{canonical_uri}"

        payload_hash = hashlib.sha256(payload).hexdigest()
        t = datetime.now(timezone.utc)
        amz_date = t.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = t.strftime("%Y%m%d")

        header_pairs = []
        if content_type:
            header_pairs.append(("content-type", content_type))
        header_pairs.extend([
            ("host", host),
            ("x-amz-content-sha256", payload_hash),
            ("x-amz-date", amz_date),
        ])
        header_pairs.sort(key=lambda x: x[0])

        canonical_headers = "".join(f"{k}:{v}\n" for k, v in header_pairs)
        signed_headers = ";".join(k for k, _ in header_pairs)
        canonical_request = (
            f"{method}\n{canonical_uri}\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
        )

        algorithm = "AWS4-HMAC-SHA256"
        credential_scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = (
            f"{algorithm}\n{amz_date}\n{credential_scope}\n"
            f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
        )

        signing_key = self._get_signature_key(date_stamp)
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        authorization_header = (
            f"{algorithm} Credential={self.access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        headers: Dict[str, str] = {
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
            "Authorization": authorization_header,
        }
        if content_type:
            headers["Content-Type"] = content_type

        req = urllib.request.Request(
            full_url,
            data=payload if method in ("PUT", "POST") else None,
            headers=headers,
            method=method,
        )
        return req, full_url

    def upload_file(self, local_path: str, key: str, content_type: str = "application/octet-stream") -> str:
        """Upload file using standard library PUT with AWS SigV4 authorization."""
        with open(local_path, "rb") as f:
            data = f.read()

        req, full_url = self._build_signed_request("PUT", key, payload=data, content_type=content_type)
        with urllib.request.urlopen(req, timeout=120) as resp:
            if resp.status not in (200, 201, 204):
                raise RuntimeError(f"S3 upload returned unexpected status: {resp.status}")
        return full_url

    def download_file(self, key: str, dest_path: str) -> None:
        """Download file from S3/B2/R2 using SigV4 GET request."""
        req, _ = self._build_signed_request("GET", key)
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with urllib.request.urlopen(req, timeout=120) as resp, open(dest_path, "wb") as out_file:
            shutil.copyfileobj(resp, out_file)

    def delete_file(self, key: str) -> bool:
        """Delete object from S3/B2/R2 bucket."""
        req, _ = self._build_signed_request("DELETE", key)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status in (200, 202, 204)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return True
            raise

    def _object_path(self, key: str) -> str:
        return f"/{self.bucket_name}/{urllib.parse.quote(key.lstrip('/'), safe='-_.~/')}"

    def presigned_url(self, key: str, expires_seconds: int) -> str:
        """Build a temporary GET link that works without credentials."""
        host = urllib.parse.urlparse(self.endpoint_url).netloc
        uri = self._object_path(key)
        now = datetime.now(timezone.utc)
        date_stamp = now.strftime("%Y%m%d")
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        query = urllib.parse.urlencode(
            sorted({
                "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
                "X-Amz-Credential": f"{self.access_key}/{scope}",
                "X-Amz-Date": amz_date,
                "X-Amz-Expires": str(expires_seconds),
                "X-Amz-SignedHeaders": "host",
            }.items()),
            quote_via=urllib.parse.quote,
            safe="-_.~",
        )
        canonical = f"GET\n{uri}\n{query}\nhost:{host}\n\nhost\nUNSIGNED-PAYLOAD"
        to_sign = f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
        signature = hmac.new(self._get_signature_key(date_stamp), to_sign.encode(), hashlib.sha256).hexdigest()
        return f"{self.endpoint_url}{uri}?{query}&X-Amz-Signature={signature}"

    def head_bucket(self) -> Tuple[bool, str]:
        """Verify bucket existence and credentials via SigV4 HEAD request."""
        req, _ = self._build_signed_request("HEAD", "")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status in (200, 204):
                    return True, f"Bucket '{self.bucket_name}' reachable and authenticated"
                return False, f"Unexpected status {resp.status} probing bucket '{self.bucket_name}'"
        except urllib.error.HTTPError as exc:
            return False, f"Bucket authentication/probe failed (HTTP {exc.code})"
        except Exception as exc:
            return False, f"Bucket connection error: {type(exc).__name__}"


class SupabaseStorageClient:
    """Lightweight pure standard library client for Supabase Storage REST API (1 GB free, no card)."""

    def __init__(self, supabase_url: str, service_role_key: str, bucket_name: str) -> None:
        self.base_url = supabase_url.rstrip("/")
        self.service_role_key = service_role_key.strip()
        self.bucket_name = bucket_name.strip()

    def _auth_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.service_role_key}",
            "apikey": self.service_role_key,
        }
        if extra:
            headers.update(extra)
        return headers

    def upload_file(self, local_path: str, key: str, content_type: str = "application/octet-stream") -> str:
        """Upload file to private Supabase Storage bucket with upsert enabled."""
        clean_key = key.lstrip("/")
        encoded_key = urllib.parse.quote(clean_key, safe="-_.~/")
        url = f"{self.base_url}/storage/v1/object/{self.bucket_name}/{encoded_key}"
        with open(local_path, "rb") as f:
            data = f.read()

        headers = self._auth_headers({
            "Content-Type": content_type,
            "x-upsert": "true",
        })
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            if resp.status not in (200, 201):
                raise RuntimeError(f"Supabase Storage upload returned unexpected status: {resp.status}")
        return f"{self.base_url}/storage/v1/object/authenticated/{self.bucket_name}/{encoded_key}"

    def download_file(self, key: str, dest_path: str) -> None:
        """Download file from private Supabase Storage bucket."""
        clean_key = key.lstrip("/")
        encoded_key = urllib.parse.quote(clean_key, safe="-_.~/")
        url = f"{self.base_url}/storage/v1/object/authenticated/{self.bucket_name}/{encoded_key}"
        req = urllib.request.Request(url, headers=self._auth_headers(), method="GET")
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with urllib.request.urlopen(req, timeout=120) as resp, open(dest_path, "wb") as out_file:
            shutil.copyfileobj(resp, out_file)

    def delete_file(self, key: str) -> bool:
        """Delete object from Supabase Storage bucket."""
        clean_key = key.lstrip("/")
        encoded_key = urllib.parse.quote(clean_key, safe="-_.~/")
        url = f"{self.base_url}/storage/v1/object/{self.bucket_name}/{encoded_key}"
        req = urllib.request.Request(url, headers=self._auth_headers(), method="DELETE")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status in (200, 204)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return True
            raise


    def presigned_url(self, key: str, expires_seconds: int) -> str:
        """Ask Supabase for a temporary GET link that works without credentials."""
        encoded_key = urllib.parse.quote(key.lstrip("/"), safe="-_.~/")
        req = urllib.request.Request(
            f"{self.base_url}/storage/v1/object/sign/{self.bucket_name}/{encoded_key}",
            data=json.dumps({"expiresIn": expires_seconds}).encode(),
            headers=self._auth_headers({"Content-Type": "application/json"}),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            signed = json.loads(resp.read())["signedURL"]
        return f"{self.base_url}/storage/v1{signed}"


StorageClient = Union[AwsSigV4Client, SupabaseStorageClient]


class PersistentStorageService:
    """Unified persistent artifact storage service supporting B2, Supabase Storage, R2, S3, and local disk."""

    @classmethod
    def _resolve_s3_config(cls) -> Tuple[str, str, str, str, str, str]:
        """Resolve S3/B2/R2 connection parameters with R2 backward compatibility."""
        endpoint = (settings.S3_ENDPOINT_URL or settings.R2_ENDPOINT_URL or "").strip()
        if not endpoint and settings.R2_ACCOUNT_ID:
            endpoint = f"https://{settings.R2_ACCOUNT_ID.strip()}.r2.cloudflarestorage.com"
        bucket = (settings.S3_BUCKET_NAME or settings.R2_BUCKET_NAME or "vantyx-renders").strip()
        access_key = (settings.S3_ACCESS_KEY_ID or settings.R2_ACCESS_KEY_ID or "").strip()
        secret_key = (settings.S3_SECRET_ACCESS_KEY or settings.R2_SECRET_ACCESS_KEY or "").strip()
        region = _infer_s3_region(endpoint, settings.S3_REGION)
        public_url = (settings.S3_PUBLIC_URL or settings.R2_PUBLIC_URL or "").strip()
        return endpoint, bucket, access_key, secret_key, region, public_url

    @classmethod
    def get_active_provider(cls) -> str:
        """Determine the effectively configured persistent storage backend."""
        provider = (settings.STORAGE_PROVIDER or "local").strip().lower()

        has_supabase = bool(settings.SUPABASE_URL.strip() and settings.SUPABASE_SERVICE_ROLE_KEY.strip())
        endpoint, bucket, ak, sk, _, _ = cls._resolve_s3_config()
        has_s3 = bool(endpoint and bucket and ak and sk)

        if provider == "supabase":
            return "supabase" if has_supabase else "local"
        if provider in ("b2", "s3", "r2"):
            return provider if has_s3 else "local"

        # Auto-detect if cloud credentials were supplied even when STORAGE_PROVIDER left at default
        if has_s3:
            return "b2" if "backblazeb2.com" in endpoint.lower() else ("r2" if "r2.cloudflarestorage.com" in endpoint.lower() else "s3")
        if has_supabase:
            return "supabase"
        return "local"

    @classmethod
    def is_cloud_storage_configured(cls) -> bool:
        """Return True only when a persistent cloud storage provider has complete credentials."""
        return cls.get_active_provider() != "local"

    @classmethod
    def get_storage_status(cls) -> Dict[str, Any]:
        """Return truthful diagnostic status for health checks without exposing credentials."""
        configured_provider = (settings.STORAGE_PROVIDER or "local").strip().lower()
        active_provider = cls.get_active_provider()

        if active_provider == "supabase":
            return {
                "configured_provider": configured_provider,
                "active_provider": "supabase",
                "is_persistent": True,
                "bucket": settings.SUPABASE_STORAGE_BUCKET,
                "status": "healthy",
                "message": f"Supabase persistent storage active (bucket: {settings.SUPABASE_STORAGE_BUCKET})",
            }

        if active_provider in ("b2", "s3", "r2"):
            endpoint, bucket, _, _, region, _ = cls._resolve_s3_config()
            label = {"b2": "Backblaze B2", "r2": "Cloudflare R2", "s3": "S3-compatible"}[active_provider]
            return {
                "configured_provider": configured_provider,
                "active_provider": active_provider,
                "is_persistent": True,
                "bucket": bucket,
                "region": region,
                "status": "healthy",
                "message": f"{label} persistent storage active (bucket: {bucket}, region: {region})",
            }

        # Local disk only
        if configured_provider != "local":
            return {
                "configured_provider": configured_provider,
                "active_provider": "local",
                "is_persistent": False,
                "bucket": None,
                "status": "ephemeral_local" if settings.is_production else "degraded",
                "message": (
                    f"STORAGE_PROVIDER='{configured_provider}' requested but credentials are missing. "
                    "Falling back to ephemeral local disk."
                ),
            }

        return {
            "configured_provider": "local",
            "active_provider": "local",
            "is_persistent": False,
            "bucket": None,
            "status": "ephemeral_local" if settings.is_production else "healthy",
            "message": (
                "Ephemeral local filesystem active (files lost on container restart and isolated from GitHub Actions). "
                "Configure Backblaze B2 (10 GB free, no card) or Supabase Storage (1 GB free, no card)."
                if settings.is_production
                else f"Local filesystem storage active ({os.path.abspath(settings.DATA_DIR)})"
            ),
        }

    @classmethod
    def _get_client(cls) -> Optional[StorageClient]:
        active = cls.get_active_provider()
        if active == "local":
            return None
        if active == "supabase":
            return SupabaseStorageClient(
                supabase_url=settings.SUPABASE_URL,
                service_role_key=settings.SUPABASE_SERVICE_ROLE_KEY,
                bucket_name=settings.SUPABASE_STORAGE_BUCKET,
            )
        endpoint, bucket, ak, sk, region, _ = cls._resolve_s3_config()
        return AwsSigV4Client(
            endpoint_url=endpoint,
            bucket_name=bucket,
            access_key=ak,
            secret_key=sk,
            region=region,
        )

    @classmethod
    def test_connection(cls) -> Tuple[bool, str]:
        """Perform a real connectivity & credential check against configured persistent storage."""
        client = cls._get_client()
        if not client:
            return False, "Persistent cloud storage is not configured (missing R2/S3/B2/Supabase credentials)."
        if isinstance(client, AwsSigV4Client):
            return client.head_bucket()
        # Supabase Storage bucket metadata probe
        try:
            url = f"{client.base_url}/storage/v1/bucket/{client.bucket_name}"
            req = urllib.request.Request(url, headers=client._auth_headers(), method="GET")
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status == 200:
                    return True, f"Supabase bucket '{client.bucket_name}' reachable and authenticated"
                return False, f"Supabase bucket check returned HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            return False, f"Supabase bucket probe failed (HTTP {exc.code})"
        except Exception as exc:
            return False, f"Supabase connection error: {type(exc).__name__}"

    @classmethod
    async def upload_render_artifacts(
        cls,
        render_job: RenderJob,
        mp4_path: str,
        thumb_path: Optional[str] = None,
        require_persistent: Optional[bool] = None,
    ) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """Upload completed MP4 short and thumbnail to persistent storage.

        In production (or when require_persistent=True), missing credentials or
        upload failures raise PersistentStorageError rather than silently relying
        on ephemeral local disks.

        Returns: (storage_key, storage_url, thumbnail_storage_key)
        """
        if not os.path.exists(mp4_path):
            raise FileNotFoundError(f"Cannot upload missing MP4 file: {mp4_path}")

        must_persist = settings.is_production if require_persistent is None else require_persistent
        mp4_filename = os.path.basename(mp4_path)
        date_folder = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        video_key = f"renders/{date_folder}/{mp4_filename}"

        client = cls._get_client()
        if not client:
            if must_persist:
                raise PersistentStorageError(
                    "Persistent object storage (Cloudflare R2 / S3 / B2 / Supabase) is required in production, "
                    "but credentials are missing. Refusing to rely on ephemeral local filesystem."
                )
            logger.info(
                f"[PersistentStorage] Cloud storage not configured (non-production). Retaining local artifact: {mp4_path}"
            )
            return None, None, None

        active = cls.get_active_provider()
        logger.info(f"[PersistentStorage] Uploading render #{render_job.id} to {active}: {video_key}")
        try:
            url = client.upload_file(mp4_path, video_key, content_type="video/mp4")
            _, _, _, _, _, public_base = cls._resolve_s3_config()
            public_url = f"{public_base.rstrip('/')}/{video_key}" if (public_base and active != "supabase") else url

            thumb_key = None
            if thumb_path and os.path.exists(thumb_path):
                thumb_filename = os.path.basename(thumb_path)
                thumb_key = f"thumbnails/{date_folder}/{thumb_filename}"
                client.upload_file(thumb_path, thumb_key, content_type="image/jpeg")

            logger.info(f"[PersistentStorage] Successfully stored render #{render_job.id} in {active} ({video_key})")
            return video_key, public_url, thumb_key

        except Exception as exc:
            logger.error(f"[PersistentStorage] Upload failed for render #{render_job.id}: {exc}")
            raise PersistentStorageError(
                f"Persistent storage upload failed for render #{render_job.id}: {type(exc).__name__}"
            ) from exc

    @classmethod
    async def temporary_url(cls, render_job: RenderJob, expires_seconds: int = 3600) -> Optional[str]:
        """Short-lived link to a finished video, or None when it is not in cloud storage."""
        client = cls._get_client()
        if not client or not render_job.storage_key:
            return None
        return await asyncio.to_thread(client.presigned_url, render_job.storage_key, expires_seconds)

    @classmethod
    async def ensure_local_media_available(cls, render_job: RenderJob) -> Optional[str]:
        """Ensure the rendered MP4 file is available on local disk.

        Returns local path immediately if present, or downloads it from persistent
        cloud storage (B2 / Supabase / R2 / S3) into local EXPORT_DIR cache.
        """
        if render_job.output_file_path and os.path.exists(render_job.output_file_path):
            if os.path.getsize(render_job.output_file_path) > 1024:
                return render_job.output_file_path

        storage_key = getattr(render_job, "storage_key", None)
        if not storage_key:
            logger.warning(
                f"[PersistentStorage] Job #{render_job.id} has no local file and no storage_key registered."
            )
            return None

        client = cls._get_client()
        if not client:
            logger.error(
                f"[PersistentStorage] Cannot download key '{storage_key}': Cloud storage not configured."
            )
            return None

        export_dir = Path(settings.EXPORT_DIR).resolve()
        export_dir.mkdir(parents=True, exist_ok=True)
        dest_filename = os.path.basename(storage_key)
        dest_path = str(export_dir / dest_filename)

        logger.info(f"[PersistentStorage] Retrieving media ({storage_key}) -> {dest_path}")
        try:
            await asyncio.to_thread(client.download_file, storage_key, dest_path)
            if os.path.exists(dest_path) and os.path.getsize(dest_path) > 1024:
                render_job.output_file_path = dest_path
                return dest_path
            logger.error(f"[PersistentStorage] Download completed but file empty: {dest_path}")
            return None
        except Exception as exc:
            logger.error(f"[PersistentStorage] Failed to download {storage_key}: {exc}")
            return None

    @classmethod
    async def ensure_local_thumbnail_available(cls, render_job: RenderJob) -> Optional[str]:
        """Ensure the rendered JPEG thumbnail is available on local disk."""
        if render_job.thumbnail_path and os.path.exists(render_job.thumbnail_path):
            if os.path.getsize(render_job.thumbnail_path) > 0:
                return render_job.thumbnail_path

        thumb_key = getattr(render_job, "thumbnail_storage_key", None)
        if not thumb_key:
            return None

        client = cls._get_client()
        if not client:
            return None

        export_dir = Path(settings.EXPORT_DIR).resolve()
        export_dir.mkdir(parents=True, exist_ok=True)
        dest_path = str(export_dir / os.path.basename(thumb_key))

        try:
            await asyncio.to_thread(client.download_file, thumb_key, dest_path)
            if os.path.exists(dest_path) and os.path.getsize(dest_path) > 0:
                render_job.thumbnail_path = dest_path
                return dest_path
            return None
        except Exception as exc:
            logger.error(f"[PersistentStorage] Failed to download thumbnail {thumb_key}: {exc}")
            return None

    @classmethod
    async def cleanup_render_artifacts(cls, render_job: RenderJob) -> Dict[str, bool]:
        """Delete remote cloud objects for a RenderJob to stay within free-tier quotas."""
        results = {"video_deleted": False, "thumbnail_deleted": False}
        client = cls._get_client()
        if not client:
            return results

        if getattr(render_job, "storage_key", None):
            try:
                results["video_deleted"] = client.delete_file(render_job.storage_key)
            except Exception as exc:
                logger.warning(f"[PersistentStorage] Cleanup failed for {render_job.storage_key}: {exc}")

        if getattr(render_job, "thumbnail_storage_key", None):
            try:
                results["thumbnail_deleted"] = client.delete_file(render_job.thumbnail_storage_key)
            except Exception as exc:
                logger.warning(f"[PersistentStorage] Thumbnail cleanup failed for {render_job.thumbnail_storage_key}: {exc}")

        return results
