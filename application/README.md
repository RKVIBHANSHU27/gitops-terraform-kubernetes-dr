# Disaster Recovery Test Application

A Python standard library HTTP server with SQLite is the stateful application used for disaster recovery tests. It stores and returns synthetic records, so that recovery can be verified record-by-record.

Each record contains an `id`, `client_ref` (a unique one), a `value`, and a UTC timestamp `stored_at`. A JSON write return HTTP 201 only after the transaction is committed (SQLite runs in `synchronous=FULL` mode).

## HTTP API

| Method and path | Behaviour |
| --- | --- |
| `POST /records` | Create a record (`client_ref`, `value`); duplicates return 409 |
| `GET /records` | Stream all records as JSON |
| `GET /latest` | Return the newest record |
| `GET /status` | Return the record count and latest ID |
| `GET /healthz` | Check that a basic SQLite query succeeds |
| `GET /` | Browser form showing the latest 100 records |

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `DB_PATH` | `data/records.sqlite3` (`/data/records.sqlite3` in Docker) | SQLite database file |
| `PORT` | `8080` | HTTP port |

## Build and run with Docker

Build the image from the repository root:

```powershell
docker build -t dr-test-app:local .\application
```

Run it locally with a named volume, so records survive container replacement:

```powershell
docker volume create dr-test-data
docker run -d --name dr-test-app -p 127.0.0.1:8081:8080 --mount source=dr-test-data,target=/data dr-test-app:local
```

Then open http://localhost:8081.

This image used in the experiment was pushed to GitHub Container Registry and is pinned by the digest in `kubernetes/app.yaml`. To use your own image, tag it and push it, then change the digest in the manifest:

```powershell
docker tag dr-test-app:local ghcr.io/<your-user>/dr-test-app:latest
docker push ghcr.io/<your-user>/dr-test-app:latest
```

## Run without Docker and test

```powershell
python .\application\app.py
python -m unittest discover -s .\application\tests -v
```

## In Kubernetes

The application is deployed to the `thesis-dr` namespace via `kubernetes/app.yaml` as a single replica Deployment (Recreate strategy) on the worker with a local path PersistentVolumeClaim and a NodePort Service listening on port 30080. Applying the manifest does not restore data; the database is restored using `scripts/restore-data.sh`.

For setup and experiment instructions, please refer to the Configuration Manual.