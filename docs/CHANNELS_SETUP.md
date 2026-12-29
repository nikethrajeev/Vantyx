# Setting up your channels

Everything here is free. VANTYX starts in **practice mode**: it goes through every step but posts nothing until you turn practice mode off.

## 1. Lock the app (needed online)

In the Render dashboard, set:

| Setting | Value |
|---|---|
| `OWNER_PASSWORD` | Your password, 12 or more characters |
| `SECRET_KEY` | A random value, 32 or more characters |
| `CRON_SECRET` | Another random value |

Without the password, the online app refuses every request. On your own PC you can leave it empty.

## 2. YouTube

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and turn on **YouTube Data API v3**.
2. Create an OAuth client of type **Web application**. Add this redirect address:
   `https://<your-render-app>/api/v1/distribution/oauth/callback`
3. Set `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` in Render.
4. On the OAuth consent screen, set the publishing status to **In production**. If it stays on *Testing*, Google signs you out every 7 days.
5. In VANTYX, open **Channels > Add channel**, then press **Connect**. Repeat for each YouTube channel.

Google allows 100 uploads a day for one project, shared by all your YouTube channels.

## 3. Instagram

1. Switch each Instagram account to **Creator** or **Business** (free, in the Instagram app).
2. In [Meta for Developers](https://developers.facebook.com/), create an app and add **Instagram > API setup with Instagram login**.
3. Add each of your Instagram accounts to the app. Accounts you own don't need Meta's app review.
4. Add this redirect address:
   `https://<your-render-app>/api/v1/channels/instagram/callback`
5. Set `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET` and `INSTAGRAM_REDIRECT_URI` in Render.
6. In VANTYX, add an Instagram channel and press **Connect**.

Instagram allows 100 posts a day for each account. It downloads videos from a link, so **cloud storage (step 4) is required**.

## 4. Video storage

Backblaze B2 gives 10 GB free without a card. Create a **private** bucket and an application key, then set these in Render **and** in GitHub (Settings > Secrets and variables > Actions):

| Name | In GitHub, add it as |
|---|---|
| `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | Secret |
| `S3_BUCKET_NAME`, `S3_REGION` | Variable |

## 5. Posting on time

Render's free server sleeps, so something has to wake it. On [cron-job.org](https://cron-job.org/) (free), create a job every 5 minutes:

- Address: `https://<your-render-app>/api/v1/distribution/publish-due?background=true`
- Method: `POST`
- Header: `X-Cron-Secret: <your CRON_SECRET>`

## 6. Go live

Try one video in practice mode first. Then set `MOCK_YOUTUBE_PUBLISHING=false` and/or `MOCK_INSTAGRAM_PUBLISHING=false` in Render. Channels ask for your approval on every video unless you tick **Post without asking me first**.

## Captions

Captions use free speech recognition on the machine that makes the video. GitHub Actions installs it automatically. On your PC:

```powershell
pip install -e "backend[captions]"
```

The first video downloads the speech model once. Clips where nobody talks get no captions.
