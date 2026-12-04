# Experiment Monitoring

Prometheus, Grafana and Blackbox Exporter execute on the independent observer EC2
instance. The Node Exporter deployed as a DaemonSet on each Kubernetes nodes.

Monitoring provides supporting availability and host-resource evidence only.
The recovery duration, acknowledgement logs and record-loss results come from the
observer's Python experiment scripts.

## Components

| Component | Role |
| --- | --- |
| Prometheus | Scrapes application health every 10 s and node metrics every 15 s |
| Blackbox Exporter | HTTP check of the application's `/healthz` endpoint |
| Node Exporter | CPU, memory, disk and network metrics for the server and worker |
| Grafana | Dashboard "Thesis DR Monitoring" (UTC timestamps) |
| Discovery timers | Update Prometheus targets when EC2 private addresses change |

Image digests are pinned in `observer/images.env`; the Node Exporter version is
set in `node-exporter.yaml`.

## Observer setup

Requires Docker Engine with Compose, Python 3 and the AWS CLI. The observer's
instance role needs `ec2:DescribeInstances` in `eu-west-1`.

```
cd ~/gitops-terraform-kubernetes-dr
mkdir ~/thesis-monitoring
cp -a monitoring/observer/. ~/thesis-monitoring/
cd ~/thesis-monitoring && mkdir -p targets
```

Create a private `.env` from `images.env` and add a random
`GRAFANA_ADMIN_PASSWORD`, then start the stack:

```
python3 update-target.py
python3 update-node-targets.py
sudo docker compose up -d
sudo cp systemd/*.service systemd/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now thesis-monitoring-target.timer thesis-node-targets.timer
```

## Node Exporter

On the k3s server, and again after every full-cluster rebuild:

```
sudo k3s kubectl apply -f monitoring/node-exporter.yaml
sudo k3s kubectl -n monitoring rollout status daemonset/node-exporter --timeout=180s
```

## Access and limitations

Grafana (port 3000) and Prometheus (port 9090) available on the observer's
localhost and can be accessed through an SSH tunnel from the laptop.

Prometheus retains the data for seven days or 2 GB, so each trial's metrics were
exported after every trial (`experiments/export_monitoring.py`). A successful
healthy probe does not verify database completeness, and short outages can fall
between scrapes.
