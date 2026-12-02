# Deploying to Railway

Railway runs each part of the app as its own **service** in one **project**. You need four:

| Service | Comes from | Public URL? | Volume |
|---|---|---|---|
| `db` | Docker image `pgvector/pgvector:0.8.7-pg16` | no | `/var/lib/postgresql/data` |
| `phoenix` | Docker image `arizephoenix/phoenix:version-22.0.1` | yes (trace links) | `/mnt/data` |
| `api` | this GitHub repo, folder `backend` | no | `/data/uploads` |
| `web` | this GitHub repo, folder `frontend` | yes (the app) | none |

Unlike docker-compose, `api` runs the database setup, the background worker and the API in one container
(`backend/start.sh`). That's because Railway can't share a volume between two services, and the API and
the worker both need the uploaded files.

**Use the service names exactly as written (`db`, `phoenix`, `api`, `web`)**: the variables below refer to them.

---

## 1. Create the project

1. Push this repo to GitHub.
2. Go to https://railway.com, sign in with GitHub, then click **New Project → Empty project**.

## 2. `db` (Postgres with pgvector)

1. **+ Create → Docker Image** → `pgvector/pgvector:0.8.7-pg16`. Rename the service to `db`.
2. **Variables**:
   ```
   POSTGRES_USER=copilot
   POSTGRES_PASSWORD=<a long random password>
   POSTGRES_DB=copilot
   PGDATA=/var/lib/postgresql/data/pgdata
   ```
3. Right-click the service → **Attach volume** → mount path `/var/lib/postgresql/data`.

## 3. `phoenix` (traces)

1. **+ Create → Docker Image** → `arizephoenix/phoenix:version-22.0.1`. Rename it to `phoenix`.
2. **Variables**:
   ```
   PHOENIX_WORKING_DIR=/mnt/data
   PHOENIX_ENABLE_AUTH=false
   PHOENIX_TELEMETRY_ENABLED=false
   PHOENIX_HOST=::
   PHOENIX_PORT=6006
   ```
3. **Attach volume** → `/mnt/data`.
4. **Settings → Networking → Generate Domain**, port `6006`.

## 4. `api` (API + worker)

1. **+ Create → GitHub Repo** → pick this repo. Rename it to `api`.
2. **Settings → Source → Root Directory**: `/backend`. Railway finds the Dockerfile there.
3. **Settings → Deploy → Healthcheck Path**: `/api/health`.
4. **Variables**. `${{...}}` are Railway references; type them exactly like this:
   ```
   GEMINI_API_KEY=<your key>
   DATABASE_URL=postgresql://copilot:${{db.POSTGRES_PASSWORD}}@${{db.RAILWAY_PRIVATE_DOMAIN}}:5432/copilot
   UPLOAD_DIR=/data/uploads
   PHOENIX_COLLECTOR_ENDPOINT=http://${{phoenix.RAILWAY_PRIVATE_DOMAIN}}:6006/v1/traces
   PHOENIX_PUBLIC_URL=https://${{phoenix.RAILWAY_PUBLIC_DOMAIN}}
   PORT=8000
   HOST=::
   RAILWAY_RUN_UID=0
   ```
   - `HOST=::` lets the other services reach the API over Railway's private network.
   - `RAILWAY_RUN_UID=0` lets the app write to the volume.
   - Optional variables are the same as in `.env.example`, e.g. `APP_TODAY`, `CHAT_MODEL`.
5. **Attach volume** → `/data/uploads`.
6. No public domain: only `web` talks to it.

## 5. `web` (the UI)

1. **+ Create → GitHub Repo** → the same repo. Rename it to `web`.
2. **Settings → Source → Root Directory**: `/frontend`.
3. **Variables**:
   ```
   API_UPSTREAM=http://${{api.RAILWAY_PRIVATE_DOMAIN}}:8000
   PORT=80
   ```
4. **Settings → Networking → Generate Domain**, port `80`. **This is your app's URL.**

## 6. Deploy and check

1. Click **Deploy** (top of the canvas) to apply all changes.
2. Wait until all four services are green. `api` logs should show `Schema applied`, `Seeded ads`,
   `Worker started` and `Uvicorn running`.
3. Open `https://<web domain>/api/health`. You should see `"status":"ok"` and `"llm_configured":true`.
4. Open `https://<web domain>`, upload the files from `sample_docs/`, wait for *ready*, then ask a question.
5. Tick **Developer details**, then click **View trace ↗**. It should open Phoenix on its Railway domain.

Every `git push` to `main` redeploys `api` and `web` automatically.

---

## If something goes wrong

| Symptom | Fix |
|---|---|
| UI loads, but every request gives **502 Bad Gateway** | Check `api` is green and that its `PORT=8000` and `HOST=::` are set. Check `API_UPSTREAM` on `web`. |
| `api` logs: `Waiting for the database ... ` forever | Check `DATABASE_URL`, and that the service is named `db`. |
| `api` logs: `extension "vector" is not available` | `db` must use the `pgvector/pgvector` image, not Railway's plain Postgres. |
| Upload fails with `Permission denied` | Add `RAILWAY_RUN_UID=0` to `api`. |
| Chat works but Phoenix shows no traces | Set `PHOENIX_COLLECTOR_ENDPOINT=https://${{phoenix.RAILWAY_PUBLIC_DOMAIN}}/v1/traces` (the public URL instead of the private one). |
| Trace links point to `localhost` | Set `PHOENIX_PUBLIC_URL` on `api` (after generating the Phoenix domain), then redeploy `api`. |

## Before sharing the link

- **Anyone with the URL can chat.** Each question spends your Gemini credit, and the app has no login
  (users are picked from a menu). Share the URL only with reviewers, and set a spending limit for your key
  in Google AI Studio / Google Cloud.
- **Phoenix has no login** (`PHOENIX_ENABLE_AUTH=false`), so anyone with its URL can read the traces,
  which include chat text and document excerpts. Upload only the fictional sample material.
- **Cost**: four small services fit in Railway's Hobby plan ($5/month of usage included). Remove the
  project when the review is done.
