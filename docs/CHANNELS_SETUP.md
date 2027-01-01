# Setting up VANTYX online

Everything here is free. Once it is set up, no computer of yours has to be on:

- **GitHub Actions** makes videos several times a day. Its timer often runs late.
- **YouTube** gets approved public videos up to 4 days early and publishes them itself, exactly on time.
- **Render** runs the dashboard. It may sleep, and posting still works.

VANTYX starts in **practice mode**: it does everything except really post. You turn that off in step 7.

## Where the settings go

| Place | Where |
|---|---|
| **Render** | Your service > Environment |
| **GitHub secret** | Repository > Settings > Secrets and variables > Actions > Secrets |
| **GitHub variable** | Same page, Variables tab |

Never put keys in a file, a chat or a screenshot. The repository is public.

## 1. Password and security keys

| Name | Render | GitHub secret | Value |
|---|---|---|---|
| `OWNER_PASSWORD` | yes | no | Your password, 12 or more characters |
| `SECRET_KEY` | yes | no | Random, 32 or more characters |
| `TOKEN_ENCRYPTION_KEY` | yes | yes | Random, 32 or more characters |
| `DATABASE_URL` | yes | yes | Already in Render: copy it to GitHub |

`TOKEN_ENCRYPTION_KEY` must be **exactly the same** in both places, so copy it from Render. Render can make random values with its **Generate** button.

In Render, also set `GITHUB_REPOSITORY` to `nikethrajeev/Vantyx`, because the repository's address changed.

## 2. AI key

Get a free key at [Google AI Studio](https://aistudio.google.com/apikey). Add it as the GitHub secret `GEMINI_API_KEY`. Render does not need it.

## 3. Stock footage key

Sign in to Pixabay and copy the key shown on its [API page](https://pixabay.com/api/docs/). Add it as the GitHub secret `PIXABAY_API_KEY`. Render does not need it.

## 4. Video storage

[Backblaze B2](https://www.backblaze.com/cloud-storage) gives 10 GB free. Create a **private** bucket and an application key.

| Name | Render | GitHub |
|---|---|---|
| `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | yes | secret |
| `S3_BUCKET_NAME`, `S3_REGION` | yes | variable |

Automatic videos are deleted from storage two weeks after they are posted. They stay on YouTube and Instagram.

## 5. YouTube

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and turn on **YouTube Data API v3**.
2. Create an OAuth client of type **Web application** with this redirect address:
   `https://vantyx-xni7.onrender.com/api/v1/distribution/oauth/callback`
3. Add `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` in Render and as GitHub secrets.
4. On the OAuth consent screen, set the publishing status to **In production**. If it stays on *Testing*, Google signs you out every 7 days.

Google allows 100 uploads a day, shared by all your YouTube channels.

## 6. Instagram

1. Switch each account to **Creator** or **Business** (free, in the Instagram app).
2. In [Meta for Developers](https://developers.facebook.com/), create an app and add **Instagram > API setup with Instagram login**.
3. Add your Instagram accounts to the app, and this redirect address:
   `https://vantyx-xni7.onrender.com/api/v1/channels/instagram/callback`
4. Add `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET` in Render and as GitHub secrets.

To post the same videos as a YouTube channel, set the Instagram channel to **Only videos I add** and choose the YouTube
channel under **Also post every video from**.

## 7. Add channels and go live

1. Open VANTYX > **Channels** > **Add channel**. Choose *Automatic AI stories* or *Automatic clips*, then press **Connect**.
2. In GitHub > **Actions** > **Autopilot - make videos**, press **Run workflow**. Watch the results on the Channels page.
3. When you like them, set `MOCK_YOUTUBE_PUBLISHING` and `MOCK_INSTAGRAM_PUBLISHING` to `false`, **both** as GitHub variables and in Render.

## 8. How it keeps running by itself

GitHub skips many of its scheduled runs, so VANTYX does not depend on any single one:

- Videos are made up to 3 days ahead, and YouTube publishes them at the exact time.
- Every scheduled run, of either workflow, starts a new video run when a channel needs one.
- Whenever the website is awake, it posts due videos and starts a video run when a channel needs one. A free
  [Google Apps Script](https://script.google.com/) timer opens `https://vantyx-xni7.onrender.com/api/v1/health` every hour,
  which wakes it. Opening more often uses up Render's free hours.

**Instagram** cannot publish at a set time by itself, so its posts can be up to about an hour late.

## 9. Clips from your own videos

On a channel's card, press **Make clips from my video** and choose a video you recorded or made (with sound, best under 15
minutes, at most 1 GB). VANTYX looks at what works on that channel and what is popular in its niche, picks up to 5
moments and cuts them into Shorts. They wait under **Needs you**: check them, change the title or the time, then press
**Approve**. The uploaded video is deleted once its clips are made.

## 10. Original videos about any topic

Choose **Automatic original videos** with **True stories about the topic**, and type the topic in full, for example
`Grand Theft Auto` instead of `GTA`. VANTYX takes real facts from Wikipedia, looks at which Shorts about the topic are
popular, writes its own script and shows it over free stock footage. It never uses other people's videos, so the pictures
are real-life scenes, not game or film footage.

## 11. The gaming look

Videos about a channel's topic get a beat made from scratch, a counter for each fact, captions that pop up three words at
a time, and big words on the last picture. The **Puck** voice comes from Google. Only about 10 requests a day are free, and
other tools using the same Google project share them, so VANTYX falls back to Michael.

**Split screen:** press **Make clips from my video**, tick **Compare two videos on a split screen**, and choose both. VANTYX
writes the commentary and picks matching moments. Use only videos you made, or whose owner agreed in writing.

## 12. Gameplay library

Press **Make clips from my video**, choose **Keep it as gameplay for all new videos**, and add the credit its owner asks
for. From then on every new video on that channel shows moments from the library instead of stock footage, and the credit
is added to its description. Only add videos you recorded, or whose creator allows reuse in writing. The library holds
6 GB. Several videos give more variety.

## 13. Animated stories

Choose **Automatic original videos** with **Animated stories with a twist**. Gemini writes the story and directs every scene;
VANTYX draws it with its own fixed cast (`cartoon.py`), places and movements (`toon.py`). Nothing comes from other videos or
paid picture AI, so there is nothing to credit.

## Good to know

- **News** uses only headlines and Wikipedia text, and skips deaths, crime, politics and health. AI can still get things wrong, so look at your channel now and then.
- **Drama and horror** are labelled as fiction, and all stories are marked as AI-made on YouTube and Instagram.
- **Clips** come only from CC BY, CC0 and public-domain videos on Wikimedia Commons, with the creator credited.
- **Money:** YouTube can refuse to pay channels whose videos look mass-produced. Fewer, better videos are safer than many similar ones.
- **GitHub pauses schedules** after 60 days without activity in the repository. It emails you first, and one click turns them back on.
- If a run makes no videos at all, GitHub emails you. The reason is also shown on the Channels page.
