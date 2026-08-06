# Deploying to AWS EC2

Single `t3.small` instance running the whole stack under Docker Compose, with
Caddy terminating TLS. Budget roughly 30 minutes end to end.

Expected cost: about **$17/month** if left running, or **$2-4 total** if you stop
the instance between sessions (a stopped instance bills nothing for compute; you
only pay ~$1.30/month for the disk).

---

## 1. Test locally first

Do not debug the stack for the first time over SSH. From the project root, with
Docker Desktop running:

```bash
docker compose build
docker compose up
```

The first build downloads roughly 700 MB and takes several minutes. When it
settles, open <http://127.0.0.1:8080/ui/> and send one message that triggers a
policy lookup (for example "what is your return policy?") so you exercise Chroma,
the MCP server, and Claude together.

Then tear it down:

```bash
docker compose down
```

## 2. Launch the instance

In the EC2 console, in the European region closest to you:

| Setting | Value |
|---|---|
| AMI | Ubuntu Server 24.04 LTS (64-bit x86) |
| Instance type | `t3.small` |
| Key pair | Create one, download the `.pem` |
| Storage | **16 GB** gp3 (the 8 GB default is too small) |

Security group inbound rules — **only** these three:

| Type | Port | Source |
|---|---|---|
| HTTP | 80 | `0.0.0.0/0` |
| HTTPS | 443 | `0.0.0.0/0` |
| SSH | 22 | **My IP** |

Ports 8000, 8080, and 8091 stay closed. The compose file binds those to
`127.0.0.1` on the instance, so Chroma and the MCP server are unreachable from
the internet even if the security group were wrong.

## 3. Point a domain at it

Caddy needs a domain to get a certificate. If you don't own one, register a free
subdomain at <https://www.duckdns.org> and set it to the instance's public IPv4
address. Something like `store-agent.duckdns.org` works fine.

If you'd rather skip this, see *Running without a domain* at the end.

## 4. Bootstrap the instance

```bash
ssh -i your-key.pem ubuntu@<public-ip>
```

Then, on the instance:

```bash
sudo apt-get update && sudo apt-get install -y git
git clone <your-repo-url> ~/app && cd ~/app
sudo bash deploy/bootstrap.sh
exit          # log out so the docker group takes effect
```

This installs Docker, adds 2 GB of swap, and enables Docker at boot.

> **No git remote yet?** From your Windows machine instead:
> ```powershell
> scp -i your-key.pem -r C:\AI\FinalProject ubuntu@<public-ip>:~/app
> ```
> `.venv` and `chroma_data` are large and unnecessary — delete them from the copy
> or set up git first, which is much less painful for redeploys.

## 5. Configure secrets

SSH back in and create `.env` in `~/app`:

```bash
cd ~/app
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # new JWT_SECRET
nano .env
```

Set these four values:

```ini
ANTHROPIC_API_KEY=sk-ant-...
JWT_SECRET=<the value you just generated>
SITE_ADDRESS=store-agent.duckdns.org
ACME_EMAIL=you@example.com
```

Use a **fresh** `JWT_SECRET` here rather than reusing your development one, and
lock the file down:

```bash
chmod 600 .env
```

## 6. Start it

```bash
cd ~/app
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build
```

The build takes 10-20 minutes on a `t3.small` — it is CPU-bound and this
instance is burstable, so it is slower than your laptop. This is the one heavy
step; everything after is fast.

Watch it come up:

```bash
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml logs -f
```

## 7. Verify

```bash
curl -s localhost:8080/health
curl -sI https://<your-domain>/ui/
```

The first should return `{"status":"ok",...}`. The second should return `200`
with a valid certificate. Then open `https://<your-domain>/ui/` in a browser and
send a message.

Certificate issuance takes a few seconds on first request. If it fails, confirm
your DNS record resolves to the instance and that port 80 is open — Caddy needs
inbound port 80 for the ACME challenge even though the site runs on 443.

---

## Day-to-day

**Stop the instance when you're not using it.** This is what keeps the cost near
zero. Use the EC2 console (Instance state → Stop), or:

```bash
aws ec2 stop-instances --instance-ids i-xxxxxxxx
```

On restart the public IP changes unless you attach an Elastic IP, so update your
DuckDNS record after each start — or attach an Elastic IP, which is free while
associated with a running instance.

Because every service uses `restart: unless-stopped` and Docker is enabled at
boot, the app comes back on its own after a reboot. No manual start needed.

| Task | Command (from `~/app`) |
|---|---|
| Logs for one service | `docker compose logs -f api` |
| Restart everything | `docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml restart` |
| Deploy new code | `git pull && docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build` |
| Rebuild the policy index | `docker compose run --rm index python scripts/build_index.py --force` |
| Memory check | `docker stats --no-stream` |

**Set a billing alarm.** In CloudWatch, create an alarm on `EstimatedCharges`
above $5. It is free and it is the difference between forgetting the instance is
running for a month and finding out on day two.

---

## Troubleshooting

**`bootstrap.sh: /usr/bin/env: 'bash\r': No such file or directory`**
The file picked up Windows line endings in transit. Fix on the instance:
```bash
sed -i 's/\r$//' deploy/bootstrap.sh
```

**Build killed, or `docker compose up` dies partway through**
Out of memory. Confirm swap is active with `free -h`; if the Swap row shows 0B,
re-run `sudo bash deploy/bootstrap.sh`.

**`no space left on device`**
Check with `df -h`. Reclaim old build layers with `docker system prune -af`. If
the root volume is 8 GB, resize it to 16 GB in the console and run
`sudo growpart /dev/nvme0n1 1 && sudo resize2fs /dev/nvme0n1p1`.

**Chroma errors mentioning "the v1 API is deprecated"**
The Chroma server image and the `chromadb` client in `requirements.txt` have
drifted apart. They must be the same version — currently `1.5.9` in both.

**Schema changes don't appear after a redeploy**
`store.db` lives in the `store_data` named volume, which shadows the image's
`database/` directory. Changes to `init_db.py` won't apply to an existing volume.
To reseed (this destroys all data, including conversation history):
```bash
docker compose down
docker volume rm app_store_data
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d
```

**Chat connects but never answers**
Check `docker compose logs api` for Anthropic authentication errors. The most
common cause is `ANTHROPIC_API_KEY` missing from `.env` on the instance, since
`.env` is deliberately not in git.

---

## Running without a domain

For a quick demo you can serve plain HTTP on the instance's IP by setting:

```ini
SITE_ADDRESS=:80
```

Everything works, but there is no encryption — login tokens and chat content
travel in the clear. The browser will also flag the site as "Not secure," which
is a poor look in a demo. Prefer the free DuckDNS subdomain; it takes two
minutes and gets you a real certificate.
