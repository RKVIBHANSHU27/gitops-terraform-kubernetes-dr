# Disaster recovery test app

A small Python and SQLite application for comparing Terraform-only recovery
with Terraform + ArgoCD recovery. It provides a web form and API for saving
numbered test records. It uses Python's standard library; Flask is not required.

## Current progress

- Local record saving and retrieval verified.
- Two automated app tests passed on Windows after fixing database cleanup.
- Docker image built as `dr-test-app:local`.
- Records remained after replacing the Docker container with the same volume.
- EC2, k3s, ArgoCD, backup/restore and formal failure experiments are still pending.

## Project files

| Path from project root | Purpose |
| --- | --- |
| `application/app.py` | Web page, API and SQLite storage |
| `application/Dockerfile` | Builds the container image |
| `application/tests/test_app.py` | Two basic app tests |
| `kubernetes/app.yaml` | PVC, Deployment and internal Service template |
| `experiments/write_load.py` | Generates writes and logs acknowledgements |
| `experiments/compare.py` | Checks which acknowledged records survived |

## Run locally in PowerShell

Run from the project root:

```powershell
Set-Location .\application
New-Item -ItemType Directory -Path .\data -Force | Out-Null
$env:DB_PATH = Join-Path $PWD.Path 'data\records.sqlite3'
python3 .\app.py
```

Open http://localhost:8080. Stop the app with Ctrl+C. Restarting with the same
DB_PATH uses the same database. Use a second terminal for other commands.

## Run the app tests

From the `application` folder:

```powershell
python3 -m unittest discover -s .\tests -v
```

These tests use temporary databases and separate local HTTP servers. They check
saving and reading a record after database reinitialization, the status/latest
endpoints, and duplicate-reference rejection. They do not simulate a process
restart, restore a backup, or measure disaster recovery performance.

## Build and run with Docker

From the project root, build the image:

```powershell
docker build -t dr-test-app:local .\application
```

For initial setup only, create the volume and container:

```powershell
docker volume create dr-test-data
docker run -d --name dr-test-app -p 127.0.0.1:8081:8080 --mount source=dr-test-data,target=/data dr-test-app:local
```

Open http://localhost:8081. The local Python database and Docker database are
separate: Docker uses `/data/records.sqlite3` in the `dr-test-data` volume.
Building the image copies the app code, not the local database.

After changing app.py, rebuild the image first. Then replace the existing
container, keeping the same named volume. Run each command separately and
stop if a command fails:

```powershell
docker stop dr-test-app
docker rm dr-test-app
docker run -d --name dr-test-app -p 127.0.0.1:8081:8080 --mount source=dr-test-data,target=/data dr-test-app:local
```

Verify existing IDs, references and timestamps at http://localhost:8081.
Removing the container does not remove this named volume. Keep the volume;
container replacement alone does not test recovery from loss of storage.

## API

| Endpoint | Purpose |
| --- | --- |
| `GET /` | Show the form and saved records |
| `POST /records` | Save a record from JSON or the web form |
| `GET /records` | List records |
| `GET /latest` | Get the newest record, or null for an empty database |
| `GET /status` | Get record count and latest ID |
| `GET /healthz` | Basic database-connectivity check |

JSON writes require a unique `client_ref` and a nonempty `value`.
Successful writes return HTTP 201 after commit; duplicate references return 409.
The health endpoint alone does not prove complete recovery or data integrity.

## Kubernetes - later setup

The manifest is a template and has not been deployed. Replace
`REPLACE_WITH_YOUR_IMAGE:TAG` with a versioned image available to the EC2/k3s
cluster. A Docker Desktop image is not automatically available on EC2.
Confirm the kubeconfig context, storage provisioner and volume permissions
before deployment. The PVC uses the cluster's default storage class.

After those prerequisites, from the project root:

```powershell
kubectl apply -f .\kubernetes\app.yaml
kubectl rollout status deployment/dr-test-app
kubectl port-forward service/dr-test-app 8082:8080
```

Port 8082 avoids the local Python and Docker ports. Keep port-forward running,
then open http://localhost:8082. The Service is internal to the cluster.

The PVC is named `dr-test-data`. It is separate from the Docker volume with
the same name. A PVC alone is not a backup. Define and verify an off-node
SQLite backup/restore process before testing loss of the node or storage.

## Experiment scripts - prepare during pilot work

Run the scripts and retain their CSV logs outside the cluster being failed.
The paths below assume the terminal is at the project root. For an optional
local workload check against Docker:

```powershell
python3 .\experiments\write_load.py --url http://localhost:8081 --log trial-01.csv --interval 1 --count 120
```

Use a new log filename for each run. This adds synthetic records. The script
logs acknowledged writes; failed requests are printed rather than added to the
CSV. Its interval is a delay between completed attempts, not an exact fixed rate.

During a planned trial, record the actual UTC failure time as the failure is
introduced. After recovery, pass that timestamp to the comparison script:

```powershell
python3 .\experiments\compare.py --url http://localhost:8081 --log trial-01.csv --failure-at '<ACTUAL-UTC-FAILURE-TIMESTAMP>'
```

Replace the placeholder, and use the actual app URL for the environment.
Synchronize the measurement clocks. The comparison reports missing acknowledged
records and the gap to the latest surviving pre-failure acknowledgement.
That gap is an approximation; missing records elsewhere must also be reported.
Set the RPO target separately before testing.

These scripts do not inject failures, perform recovery, measure RTO, or verify
configuration consistency. CA2 identifies four failure categories: infrastructure,
Kubernetes nodes, applications and configurations. Define each scenario's exact
failure action, recovery procedure, timing boundaries and success criteria before
formal trials. Use the same app version, workload, initial data and backup policy
for both recovery approaches. ArgoCD does not itself restore SQLite records.

## Evidence to retain

Record the source commit and image reference; failure scenario; retained storage
and backups; acknowledgement CSV; UTC failure and recovery timestamps; recovered
record comparison; application read/write checks; and configuration checks.
Manual setup checks and the two automated tests are not formal RTO/RPO results.
