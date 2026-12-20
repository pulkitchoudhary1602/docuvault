# Deployment

From a new Ubuntu server to a working https address, in about 30 minutes. Everything runs on one small
server with Docker Compose. Caddy takes care of HTTPS.

```
Internet -- 80, 443 --> Caddy --> app.DOMAIN   --> web (nginx) --> api
                              --> files.DOMAIN --> rustfs (only signed downloads)
```

Nothing but Caddy can be reached from outside. The files: [docker-compose.prod.yml](../docker-compose.prod.yml)
(used on top of `docker-compose.stack.yml`), [Caddyfile](../deploy/caddy/Caddyfile),
[.env.production.example](../.env.production.example) and [scripts/deploy/](../scripts/deploy/).

## 1. Create the server

- Ubuntu 22.04 or 24.04, 64-bit (x86), **2 processors, 4 GB of memory**, 30 GB of disk or more
- With your **SSH key**. If you have none, run `ssh-keygen -t ed25519` on your computer, and give the provider
  the content of the file that ends with `.pub`.
- With a **static public IP address**. Otherwise it can change when the server is off, and the app's address
  stops working.
- The provider's firewall must let in **80 (TCP) and 443 (TCP and UDP) from everywhere**, and **22 (TCP) only from
  your own IP address**.

Below, `203.0.113.7` stands for the server's IP address.

### Azure

- The VM's page > Networking: add inbound rules to the network security group for 80 and 443. In the rule for 22,
  change the source to "My IP address". (If that changes one day, update the rule.)
- Check the size before you create it: the VMs that are free for 12 months have had only 1 GB of memory, which is
  not enough. Larger ones use up your credit.
- **Shut it down when you don't need it**, with the button "Stop" in the portal. Only then (status "Stopped
  (deallocated)") does the computing cost nothing. Shutting down inside the VM isn't enough. The disk and
  the IP address may still cost something. After a start, the app comes back by itself.

### Oracle Cloud

- In the subnet's security list, add ingress rules for 80 and 443, and limit 22 to your address.
- Oracle's Ubuntu images have their own firewall, and ufw can make them unable to start. So `bootstrap_vm.sh` leaves
  it as it is there.
- The free servers with enough memory have **Arm** processors (Ampere). All the images that we use exist for Arm
  (`linux/arm64`), but the app **hasn't been tested** on it. The free x86 servers have only 1 GB.

## 2. Choose the address

The app needs two names that lead to the server: `app.DOMAIN` and `files.DOMAIN`.

| You have | `DOMAIN` | What to do |
| --- | --- | --- |
| A domain | `example.com`, or a part of it like `docs.example.com` | Create two A records, `app` and `files`, with the server's IP address. No AAAA records |
| No domain | `203-0-113-7.sslip.io` (the IP address with dashes) | Nothing. sslip.io answers for every IP address |

**The catch with sslip.io:** Let's Encrypt limits how many certificates each domain gets per week, and you may share
that limit with everyone who uses sslip.io. If it's used up, there's no certificate. Then take another free name:
for example, register one at [duckdns.org](https://www.duckdns.org), enter your server's IP address there, and use
`yourname.duckdns.org`. Names in front of it, like `app.`, work automatically.

Setting `ACME_EMAIL` also helps: Caddy can then try a second certificate authority.

## 3. Prepare the server

On **your computer**, in the folder of this project. The name of the first user depends on the provider (often
`azureuser` or `ubuntu`).

```
scp scripts/deploy/bootstrap_vm.sh azureuser@203.0.113.7:
ssh azureuser@203.0.113.7
```

On **the server**:

```bash
sudo bash bootstrap_vm.sh
```

It installs Docker, creates the user `deploy`, turns on the firewall and automatic security updates, adds 2 GB of swap,
and allows SSH only with keys.

**Leave this window open.** Check in a second one that `ssh deploy@203.0.113.7` works. If the script said so,
restart the server with `sudo reboot`.

## 4. Get the code

As the user `deploy`:

```bash
ssh deploy@203.0.113.7
git clone https://github.com/YOU/docuvault.git /opt/docuvault
cd /opt/docuvault
```

If the repository is private, first create a key that can only read it:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N ""
cat ~/.ssh/id_ed25519.pub
```

On GitHub, add this under Settings > Deploy keys of the repository, without write access. Then clone
`git@github.com:YOU/docuvault.git` instead.

## 5. Settings and secrets

```bash
bash scripts/deploy/gen_secrets.sh 203-0-113-7.sslip.io     # your DOMAIN
```

This creates `.env.production` with random secrets that only `deploy` can read. To change other settings, use
`nano .env.production`. They are explained in the file.

People need an **invite code** to register. To see yours:

```bash
grep REGISTRATION_INVITE_CODE .env.production
```

If you make it empty, anyone can register.

## 6. Start

```bash
bash scripts/deploy/deploy.sh
```

The first time takes several minutes. At the end, it prints the address, `https://app.DOMAIN`. Open it, register,
upload a file, search for a word in it, and **download it**. Downloads use the second name, so they are a
separate test.

## Updating

```bash
cd /opt/docuvault
bash scripts/deploy/deploy.sh
```

It gets the newest version, builds it, checks the settings, backs up the database, updates it, and restarts what has
changed. The app is offline for a moment.

After changing `.env.production`: `bash scripts/deploy/deploy.sh --no-pull`. But the **database password** is an
exception: changing it there doesn't change it in the database.

To go back to an older version: `git checkout COMMIT`, and then `deploy.sh --no-pull`. If the new version had changed the
database tables, also restore the backup from before. Afterwards, `git checkout main`.

## Logs and status

`scripts/deploy/compose.sh` is `docker compose` with the right files:

```bash
bash scripts/deploy/compose.sh ps                       # is everything "healthy"?
bash scripts/deploy/compose.sh logs --tail 100 api      # or worker, beat, caddy, web, postgres...
bash scripts/deploy/compose.sh logs -f                  # all of them, live
docker stats --no-stream                                # memory and processor
df -h /                                                 # disk
```

Each service keeps at most 30 MB of logs.

> **Never** use `down -v` or `docker volume prune`: they delete the data.

### Prometheus and Grafana (optional)

They need up to 512 MB, which is tight with 4 GB.

```bash
bash scripts/deploy/compose.sh --profile monitoring up -d
```

They can't be reached from outside. On your computer, open a tunnel:

```
ssh -L 3001:172.30.251.10:3000 deploy@203.0.113.7
```

As long as it's open, Grafana is at http://localhost:3001. The user is `admin`, and the password is
`GRAFANA_ADMIN_PASSWORD` in `.env.production`. To stop them:
`bash scripts/deploy/compose.sh --profile monitoring stop grafana prometheus`.

## Backups

The data is in two places: the **database** (Postgres), and the **uploaded files** (the volume
`docuvault-prod_rustfs_data`). One is useless without the other.

```bash
bash scripts/deploy/backup.sh           # only the database: takes seconds
bash scripts/deploy/backup.sh --files   # both. The app is offline until it's done
```

Files must not be copied while RustFS is writing to them, so `--files` stops the app for that time. If documents are being
processed, it waits for them first, which can take some minutes.

The backups are in `~/docuvault-backups`, the newest 7 of each kind. To make them every night, run `crontab -e` and add:

```
15 3 * * 1-6  bash /opt/docuvault/scripts/deploy/backup.sh >> "$HOME/backup.log" 2>&1
15 3 * * 0    bash /opt/docuvault/scripts/deploy/backup.sh --files >> "$HOME/backup.log" 2>&1
```

**Copy them off the server**, or they are lost together with it. On your computer:

```
scp -r deploy@203.0.113.7:docuvault-backups .
```

They contain everything that users have uploaded, and are **not encrypted**. Keep them in a safe place, and also a copy of
`.env.production`, but separately. Without its `SECRET_KEY`, all public links stop working.

## Restoring

> This **replaces** what's there now. If it's still readable, back it up first.

**On a new server,** do steps 1 to 4. Instead of step 5, copy your saved `.env.production` to `/opt/docuvault`, and run
`chmod 600 .env.production`. If the IP address is different, correct `DOMAIN`. Copy the backups too:
`scp -r docuvault-backups deploy@203.0.113.7:`

Choose a database and a files backup **with the same time**, and then, as `deploy`:

```bash
cd /opt/docuvault
dc() { bash scripts/deploy/compose.sh "$@"; }
stamp=20260131T031500Z      # the time in the names of the backups

dc stop caddy web worker beat api rustfs       # on a new server, this does nothing
dc up -d --wait postgres

# The database
dc exec -T postgres sh -c 'dropdb --force --if-exists -U "$POSTGRES_USER" "$POSTGRES_DB" &&
  createdb -U "$POSTGRES_USER" "$POSTGRES_DB"' < /dev/null
dc exec -T postgres sh -c 'pg_restore --exit-on-error --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  < ~/docuvault-backups/database-$stamp.dump

# The files
dc create rustfs                               # makes the volume, if it's missing
docker run --rm -i --network none -v docuvault-prod_rustfs_data:/data --entrypoint sh postgres:16.16-trixie \
  -c 'find /data -mindepth 1 -delete && tar -C /data -xzf -' < ~/docuvault-backups/files-$stamp.tar.gz

bash scripts/deploy/deploy.sh --no-pull --no-backup
```

With only a database backup, leave out the part about the files. Documents uploaded after the backup are then gone.

**Try this once** on a second server, before you need it.

## If certificates fail

`bash scripts/deploy/compose.sh logs --tail 50 caddy` shows why. Look for `error`.

| Message or problem | Cause |
| --- | --- |
| `timeout`, `connection refused` | Ports 80 or 443 are closed. Check the provider's firewall, then `sudo ufw status` |
| `NXDOMAIN`, `no valid A records` | The name is wrong. On your computer, `nslookup app.DOMAIN` must show the server's IP address |
| `rateLimited`, `too many certificates` | See [the catch with sslip.io](#2-choose-the-address). Change `DOMAIN` to another name |
| The name leads to an old IP address | The server's address has changed. Correct the A records, or `DOMAIN` for sslip.io |
| It worked, and now it doesn't | Is the server's clock right (`timedatectl`)? Is the disk full (`df -h /`)? |

After changing `DOMAIN`, run `deploy.sh --no-pull`. Caddy keeps trying by itself, with longer and longer pauses. Don't
restart it again and again, which counts against the limits. And never delete the volume `caddy_data`, which holds
the certificates.

## If something else fails

| Problem | Look here |
| --- | --- |
| Downloads fail with `SignatureDoesNotMatch` | `S3_PUBLIC_ENDPOINT_URL` isn't exactly `https://files.DOMAIN`, or Caddy changes the `Host` header |
| A PDF opened with "view" is blank or downloaded | The Caddyfile gives inline PDFs a policy without `sandbox`. If the browser still refuses, its console names the rule (Content-Security-Policy or X-Frame-Options) |
| Downloads fail with a plain 404 | The link isn't signed, or `S3_BUCKET` isn't the same for Caddy and the app |
| A service restarts again and again | Its logs. In `docker inspect`, `OOMKilled: true` means that its `mem_limit` is too low |
| "Pool overlaps with other one on this address space" | Your network uses 172.30.250.0/24 or 172.30.251.0/24. Change all places in `docker-compose.prod.yml` |
| Everyone gets 429 at the same time | nginx doesn't see the real addresses: `DOCUVAULT_TRUSTED_PROXY` must be the subnet of `edge` |

## Security checklist

- [ ] SSH works only with keys: `ssh -o PubkeyAuthentication=no deploy@203.0.113.7` says "Permission denied (publickey)"
- [ ] The provider's firewall: 22 only from your address, 80 and 443 from everywhere, nothing else
- [ ] `sudo ufw status` shows the same ports (not on Oracle). Note that ports published by Docker **bypass ufw**, so this
  alone doesn't protect them
- [ ] No published internal ports: `docker ps` shows `0.0.0.0:` only for Caddy
- [ ] `.env.production` exists only on the server (and in your safe place). `ls -l` shows `-rw-------`, and
  `git status` doesn't list it
- [ ] `METRICS_TOKEN` is set, and `https://app.DOMAIN/api/metrics` shows 404
- [ ] `https://app.DOMAIN/api/docs` shows 404
- [ ] `REGISTRATION_INVITE_CODE` and `USER_STORAGE_QUOTA_MB` are set
- [ ] Only people you trust can log in as `deploy`: whoever may use Docker can become root
- [ ] Backups are copied off the server, and you have tried to restore one
- [ ] From time to time: `deploy.sh` (for updates inside the images), and `sudo reboot` if
  `/var/run/reboot-required` exists
