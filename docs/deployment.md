# Deployment: CI/CD with rollback

TwinSeek ships as a Docker image to an Azure VM. One workflow,
[`.github/workflows/pipeline.yml`](../.github/workflows/pipeline.yml), has three jobs:

```mermaid
flowchart LR
    pr["Pull request"] --> ci
    push["Push to main"] --> ci
    man1["Run workflow: deploy"] --> ci
    man2["Run workflow: rollback"] --> rb

    ci["agent_ci<br/>tests, audits, bandit, semgrep,<br/>gitleaks, shellcheck, web build,<br/>image build, Trivy, smoke test,<br/>push to GHCR by digest"]
    ci -- "main only" --> dep["agent_deploy<br/>copy deploy/ files, twinseek.sh deploy,<br/>public smoke test"]
    dep -- "failed" --> rb["agent_rollback<br/>twinseek.sh rollback"]
    dep -- "ok" --> live(["Live on https://TWINSEEK_DOMAIN"])
    rb --> live
```

| Job | Runs on | What it does |
|---|---|---|
| `agent_ci` | every PR, push to `main`, weekly, manual deploy | Five gates: **lint** (ruff, ESLint, hadolint, shellcheck, actionlint, zizmor, compose, Caddyfile), **tests**, **scans** (pip-audit, bandit, npm audit, Semgrep, gitleaks), **image** (build, Trivy, smoke test), **pre-deployment security audit** (PD-01…PD-10). On `main` it pushes `ghcr.io/<owner>/twinseek` and passes the **digest** on. See [security/predeploy-audit.md](security/predeploy-audit.md). |
| `agent_deploy` | push to `main`, manual **deploy** | Signs in to Azure with OIDC, copies `deploy/` to `/opt/twinseek` over `az ssh vm`, runs the **VM preflight** (secrets, non-default login, DNS, clock, disk, ports), then `twinseek.sh deploy <image@sha256>`, then checks `https://<domain>/healthz` from outside. |
| `agent_rollback` | automatically when `agent_deploy` fails; manual **rollback** | Runs `twinseek.sh rollback` on the VM and smoke-tests again. |

## How rollback works

Rollback happens at two levels, and they don't fight each other:

1. **On the VM, inside `deploy`.** `twinseek.sh` pulls the new image while the old one is still serving,
   stops the app, snapshots the data volume, and starts the new image. If the container isn't
   `healthy` within 180 s, it restores the snapshot and restarts the previous image right away.
2. **In the pipeline.** If anything in `agent_deploy` fails (including the public HTTPS check), `agent_rollback`
   runs `rollback --if-current <new image>`. It only acts if the failed image is still live, so a
   release the VM already rolled back isn't rolled back a second time.

Every release is an immutable digest. The VM records `current` and `previous` in `/opt/twinseek/state/`,
keeps both images locally (so rollback needs no registry), and keeps the last 5 data snapshots in
`/opt/twinseek/backups/`.

**Manual rollback:** go to Actions → CI/CD → Run workflow → `action: rollback`.

- Leave `image` empty to go back to the previous release, or paste any earlier
  `ghcr.io/...@sha256:...` from a past run's summary.
- Tick `restore_data` only if the bad release damaged data. It restores the snapshot taken just
  before that release, so **uploads and settings changes made since then are lost**. (It snapshots the
  current data first, so nothing is deleted outright.)

Rolling back twice in a row swaps back to the newer release, since `previous` and `current` trade places.

On the VM you can do the same by hand:

```bash
sudo /opt/twinseek/twinseek.sh status
sudo /opt/twinseek/twinseek.sh preflight                      # what agent_deploy checks first
sudo /opt/twinseek/twinseek.sh rollback                       # previous release
sudo /opt/twinseek/twinseek.sh rollback ghcr.io/...@sha256:… --restore-data
```

## What runs on the VM

```
/opt/twinseek/
├── docker-compose.yml   # app (not published) + Caddy on 80/443 with automatic HTTPS
├── Caddyfile
├── twinseek.sh          # deploy / rollback / status / preflight / configure
├── stack.env            # TWINSEEK_DOMAIN, NGROK_DOMAIN
├── app.env              # GEMINI_API_KEY, KB_LOGIN_USER, KB_LOGIN_PASSWORD (root, 600)
├── ngrok.env            # NGROK_AUTHTOKEN (root, 600; optional)
├── state/               # current, previous, last_backup, history.log
└── backups/             # data snapshots (last 5)
```

The app container runs as a non-root user with a read-only filesystem, no Linux capabilities and
`no-new-privileges`. Its only writable places are `/data` (the `twinseek_data` volume: documents, index,
cache, `.kb`) and a `/tmp` tmpfs. Port 8000 is never published. Caddy terminates TLS and forwards to
it over the private compose network.

## Sharing with teammates through ngrok (optional)

Besides `https://TWINSEEK_DOMAIN` (Caddy), the stack can open an ngrok tunnel to a fixed ngrok
domain. The tunnel dials out from the VM, so it needs no DNS name and no open inbound ports.
Everyone signs in with the `KB_LOGIN_USER` / `KB_LOGIN_PASSWORD` from `app.env`.

1. In the [ngrok dashboard](https://dashboard.ngrok.com): copy **Your Authtoken**, and under
   **Domains** claim your free static domain (e.g. `name.ngrok-free.app`).
2. On the VM, run the interactive setup. It asks for every secret with hidden input (Enter keeps
   the current value), offers a generated login password, writes the files root:600, runs
   preflight, and restarts the live release with the new settings:

   ```bash
   az ssh vm --ip <VM_IP> -- -t 'sudo /opt/twinseek/twinseek.sh configure'
   ```

`twinseek.sh` starts the `ngrok` service whenever `stack.env` has `NGROK_DOMAIN` and `ngrok.env`
has `NGROK_AUTHTOKEN`, so every deploy and rollback keeps the tunnel up. Leave the token empty in
`configure` to turn it off. The `ngrok` container is locked down like the app (read-only, no
capabilities, 256 MB) and the ngrok domain is added to `KB_ALLOWED_HOSTS` automatically.
Free ngrok domains show a one-time "You are about to visit" page in each browser; click through.

## One-time setup

### 1. VM

```bash
# Give the public IP a DNS name (Caddy needs one for the Let's Encrypt certificate)
az network public-ip update -g <rg> -n <vm>-ip --dns-name <label>
#   -> <label>.<region>.cloudapp.azure.com

# Install Docker and create /opt/twinseek
az ssh vm --ip <VM_IP> -- 'cat > /tmp/b.sh' < deploy/bootstrap-vm.sh
az ssh vm --ip <VM_IP> -- 'sudo TWINSEEK_DOMAIN=<label>.<region>.cloudapp.azure.com bash /tmp/b.sh'

# Fill in the secrets on the VM (never in GitHub). Preflight refuses the test/test demo login
# and passwords under 12 characters.
az ssh vm --ip <VM_IP> -- -t 'sudo /opt/twinseek/twinseek.sh configure'
```

The NSG must allow inbound 80 and 443 (80 is needed for the certificate challenge and the HTTPS redirect).

### 2. Azure identity for GitHub (OIDC, no stored password)

```bash
APP_ID=$(az ad app create --display-name twinseek-github-deploy --query appId -o tsv)
az ad sp create --id "$APP_ID"
az ad app federated-credential create --id "$APP_ID" --parameters '{
  "name": "twinseek-production",
  "issuer": "https://token.actions.githubusercontent.com",
  "subject": "repo:<owner>/TwinSeek:environment:production",
  "audiences": ["api://AzureADTokenExchange"]
}'
VM_ID=$(az vm show -g <rg> -n <vm> --query id -o tsv)
# Lets the pipeline sign in with `az ssh vm` and use sudo on this VM only
az role assignment create --assignee "$APP_ID" --role "Virtual Machine Administrator Login" --scope "$VM_ID"
# Lets `az ssh vm --ip` look the VM up
az role assignment create --assignee "$APP_ID" --role "Reader" --scope "$VM_ID"
```

The federated credential only accepts tokens from jobs in the `production` environment of this repository.

### 3. GitHub

- **Environment** `production`. Optionally add required reviewers, so every deploy and rollback waits
  for approval, and restrict it to the `main` branch.
- **Variables:** `VM_IP`, `TWINSEEK_DOMAIN`.
- **Secrets:** `AZURE_CLIENT_ID` (the `APP_ID`), `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, and
  `VM_KNOWN_HOSTS` (recommended: the output of `ssh-keyscan <VM_IP>`, which pins the VM's host key).

Until `VM_IP` is set, `agent_deploy` and `agent_rollback` are skipped and the pipeline runs CI only.
