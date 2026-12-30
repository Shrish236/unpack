# Deployment

The reference setup is one VM and one small Cloud Run service. It is meant to be cheap and simple, not highly available.

```
Browser ──HTTPS──► Cloud Run "front door" (Caddy)  ──Direct VPC egress──►  VM :8000
                                                                           ├─ api
                                                                           ├─ worker
                                                                           └─ postgres (container)
```

- **VM** (Compute Engine): runs [`docker-compose.prod.yml`](docker-compose.prod.yml): a one-shot `migrate` service, `api`, `worker` and Postgres. Data lives in `./data` and the Postgres volume.
- **Front door** ([`frontdoor/`](frontdoor/)): a stateless Caddy proxy on Cloud Run that gives the app a public HTTPS URL without a domain. The app itself cannot run on Cloud Run because the worker is always on and shares disk with the API.
- **Images**: built by [`../cloudbuild.yaml`](../cloudbuild.yaml) and pushed to Artifact Registry, tagged with the git SHA.

## First-time setup

1. Create the VM and an Artifact Registry repository, and note the Cloud Run front door URL you will use.
2. On the VM, copy [`.env.prod.example`](.env.prod.example) to `.env` (mode 600) and fill it in ([what each value does](../docs/configuration.md)). Generate secrets with `openssl rand -hex 32`.
3. Deploy the front door from `frontdoor/` with its Dockerfile.
4. Open `/setup` on the public address, enter your `SETUP_CODE`, and let GitHub create the app for sign-in and pull requests.

## Deploy a new version

```bash
gcloud builds submit                  # from the repository root: builds and pushes the image
./deploy.sh <git-sha>                 # on the VM: pulls that tag, runs migrations, restarts, checks /readyz
```

`./deploy.sh` with no argument redeploys the image named in `.env`.

The first start of version 0.4 deletes the tables of the old analysis. Back up first if you still need them.

## Backups

[`backup.sh`](backup.sh) saves the database and the encrypted session files. Run it from cron and copy the output off the machine.
Keep `TOKEN_ENCRYPTION_KEY` somewhere else: a backup is unreadable without it, which also means a stolen backup is.

To restore, unpack the files into `data/` and load the dump into an empty database:

```bash
tar xzf backups/unpack-DATE.files.tgz
```

```bash
gunzip -c backups/unpack-DATE.sql.gz | docker compose -f docker-compose.prod.yml exec -T postgres psql -U unpack -d unpack
```

Sessions that were deleted stay in older backups for up to 7 days.

## CLI releases

The CLI installs only what was signed with your release key. Make the key once with `python packaging/release.py keygen KEYFILE`, keep it off the server, and put the public half into `cli/updater.py`. For each release push a tag such as `v0.3.0`: GitHub runs all checks and attaches the wheel to a release. Download that wheel, then run `python packaging/release.py sign KEYFILE dist/cli/<wheel> --percent 10 > release.json`, and point `CLI_RELEASE_FILE` at that file. Raise the percentage when it goes well; `release.py stop release.json` ends a rollout.
