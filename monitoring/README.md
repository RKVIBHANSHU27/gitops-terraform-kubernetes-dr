# Experiment monitoring

Prometheus, Grafana and Blackbox Exporter run on the independent
observer EC2 instance. Node Exporter runs once per Kubernetes node.

The observer's Python experiment scripts remain the source of
acknowledgement logs, recovery verification and record-loss results.
Monitoring provides supporting availability and host-resource evidence.

## Components

- Prometheus: node metrics every 15 seconds; application probes every 10 seconds.
- Grafana: six-panel dashboard using UTC timestamps.
- Blackbox Exporter: HTTP 200 check of the application's /healthz endpoint.
- Node Exporter: server and worker CPU, memory, disk and network metrics.
- Discovery services: update targets when EC2 private addresses change.

Node metrics describe the whole host, including Kubernetes and other
processes; they are not application-container-only measurements.

## Requirements

The observer requires Docker Engine with Compose, Python 3 and AWS CLI.
Its instance role needs ec2:DescribeInstances in eu-west-1.

The repository is expected at:
 /home/ubuntu/gitops-terraform-kubernetes-dr

The existing thesis-worker-discovery service must maintain:
 /home/ubuntu/recovery-control/app-url.txt

Terraform permits port 9100 on the cluster nodes from the observer
security group. Application access uses port 30080.

## Fresh observer setup

Run as ubuntu, after installing the requirements and configuring
worker discovery. Use an unused destination directory.

    cd ~/gitops-terraform-kubernetes-dr
    mkdir ~/thesis-monitoring
    cp -a monitoring/observer/. ~/thesis-monitoring/
    cd ~/thesis-monitoring
    mkdir -p targets

Create a private .env from images.env and add a randomly generated
GRAFANA_ADMIN_PASSWORD. The following command refuses an existing .env:

    python3 -c 'from pathlib import Path; import os,secrets; os.umask(0o077); f=Path(".env").open("x"); f.write(Path("images.env").read_text()+"GRAFANA_ADMIN_PASSWORD="+secrets.token_hex(24)+"\n"); f.close()'

Prepare targets and start the containers:

    python3 update-target.py
    python3 update-node-targets.py
    sudo docker compose config --quiet
    sudo docker compose run --rm --no-deps --entrypoint /bin/promtool prometheus check config /etc/prometheus/prometheus.yml
    sudo docker compose up -d

Install persistent target-discovery timers:

    sudo cp systemd/*.service systemd/*.timer /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now thesis-monitoring-target.timer thesis-node-targets.timer

The image digests in images.env identify the monitoring images used.
The node-exporter manifest specifies its release version.

## Kubernetes collectors

Run on the k3s server:

    cd ~/gitops-terraform-kubernetes-dr
    sudo k3s kubectl apply -f monitoring/node-exporter.yaml
    sudo k3s kubectl -n monitoring rollout status daemonset/node-exporter --timeout=180s

Reapply this manifest when rebuilding the entire cluster.
Use the same monitoring configuration for both recovery approaches.

## Dashboard access

Grafana and Prometheus listen on observer localhost ports 3000 and 9090.
Use an authenticated SSH tunnel from the laptop.
The Grafana username is admin; its initial password is stored in .env.
A laptop IP change may require updating the restricted SSH ingress rule.

The dashboard is under:
 Dashboards > Thesis > Thesis DR Monitoring

## Evidence and limitations

Prometheus retention is limited to seven days or the configured 2 GB
TSDB retention size, whichever removes old samples sooner. This size
setting is not a hard limit on total disk usage.

Export each trial's relevant metric interval before retention removes it.
Screenshots supplement the exported data and experiment logs.

A successful health probe does not verify database completeness.
An unavailable Node Exporter target does not alone prove an EC2 failure.
Sampling and discovery intervals affect the monitoring timeline.

CloudWatch EC2 evidence collection is configured separately.
