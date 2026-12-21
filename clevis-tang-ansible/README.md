# Trust root: Tang + OpenBao

Ansible roles that set up the shared "trust root" described in [CLAUDE.md](CLAUDE.md): one standalone host running

- **Tang** for network-bound disk encryption (Clevis clients bind to it), and
- **OpenBao** (Raft storage, TLS) as the encrypted secret store, unsealed by hand.

Nothing here touches Kubernetes, and the test VM has no disk encryption, so the Clevis side (binding a LUKS volume) is not part of these roles.

## Layout

| Path | What |
| --- | --- |
| `site.yml` | Tang, then OpenBao |
| `tang.yml`, `openbao.yml` | one role each (tags `tang`, `openbao`) |
| `tang-backup-keys.yml` | copies the Tang private keys to the controller, for the offline backup |
| `roles/tang`, `roles/openbao` | the roles; every setting is in `defaults/main.yml` |
| `inventory/test.yml` | the test VM (key auth only, no secrets) |
| `inventory/group_vars/trust_root.yml` | test-network firewall sources |
| `artifacts/` | public output fetched from the host (git-ignored) |

## Requirements

- Controller: `ansible-core` (tested with 2.20) and the collections in `galaxy-requirements.yml`:
  ```bash
  ansible-galaxy collection install -r galaxy-requirements.yml
  ```
- Target: Debian or Ubuntu (x86_64 or aarch64) with internet access to the Ubuntu/Debian archive and to `pkgs.openbao.org` (the OpenBao apt repository), SSH key authentication and passwordless `sudo` for the login user. Add the host key to your `known_hosts` first and compare the fingerprint; host key checking stays on.
- Never put passwords or tokens in this repository.

## Run

```bash
ansible-playbook site.yml              # both roles
ansible-playbook site.yml --tags tang  # one role
ansible-playbook site.yml --check      # dry run; stops early on a host without Tang, as the units do not exist yet
```

Every task is idempotent: a second run reports `changed=0`. The one thing a run can do to a live system is restart OpenBao (see below).

## Tang

The role installs `tang`, moves the socket to `tang_port` (default 7500, set in a systemd drop-in), generates the keys **only if the host has none**, starts `tangd.socket` and prints the thumbprint (SHA-256) of the signing key. The same value is saved to `artifacts/<host>-tang-thumbprint.txt`.

Tang answers plain HTTP on purpose. Clients are protected by the thumbprint they pin, so always bind with a thumbprint you read from the host, never by trust on first use:

```bash
clevis luks bind -d /dev/<device> tang '{"url": "http://<tang-host>:7500", "thp": "<thumbprint>"}'
```

Keys live in `/var/lib/tang` (owner `_tang`). Tang is stateless apart from them.

**Back up the keys (offline).** The files are private keys; keep them outside this repository.

```bash
ansible-playbook tang-backup-keys.yml -e tang_backup_dest=/path/outside/this/repo
```

**Restore on a new host.** The restore only happens when the host has no keys, so a running Tang is never overwritten. An empty or incomplete backup stops the run instead of silently creating new keys, which would invalidate every bound client.

```bash
ansible-playbook tang.yml -e tang_restore_keys_dir=/path/outside/this/repo/<host>
```

The thumbprint after a restore is the same as before.

**Rotation** is not automated here. The package ships `tangd-rotate-keys -d /var/lib/tang`, which stops advertising the current keys (renames them to `.<thumbprint>.jwk`, still usable by clients that bound to them) and creates a new pair. Then rebind the clients to the new thumbprint and delete the hidden keys when no client uses them any more. Take a new backup afterwards.

**Operations:** Tang is a single point of failure for boot. Start it first after an outage (`site.yml` does) and keep the passphrase slot of every bound disk.

## OpenBao

The role adds OpenBao's apt repository (`https://pkgs.openbao.org/deb/`, written as `/etc/apt/sources.list.d/openbao.sources`), installs the `openbao` package from it and configures:

- Raft integrated storage in `/opt/openbao/data`
- an HTTPS listener (`8200` API, `8201` cluster) with TLS 1.2 or newer
- a self-signed certificate (default), or one you supply, see below
- `/etc/profile.d/openbao.sh` which sets `BAO_ADDR` and `BAO_CACERT`, so `bao status` works after login

**The role does not initialize or unseal OpenBao.** The key shares must never pass through Ansible, so both steps are manual. At the end of a run it reports whether OpenBao is not initialized, sealed, or ready.

### First start

On the host, once:

```bash
bao operator init -key-shares=5 -key-threshold=3
```

Store the 5 unseal key shares and the initial root token offline, with different people, and never in this repository or in a ticket. Then unseal (three different shares, one command each):

```bash
bao operator unseal
bao status
```

### Restarts seal it

OpenBao is sealed after every restart and has to be unsealed again by hand. The role restarts it when the configuration file or the package changes, and the run output says `SEALED` when that happened. Certificate changes only reload (SIGHUP) and do not seal. A run that changes nothing leaves an unsealed OpenBao alone.

### TLS

- `openbao_tls_mode: selfsigned` (default): ECDSA P-384 key and a self-signed certificate on the host, with `localhost`, `127.0.0.1`, the host name and `openbao_advertise_host` as names (add more with `openbao_tls_extra_sans`). It is renewed when it is within `openbao_tls_renew_before_days` of expiry and reissued when the names change. Clients must trust the certificate itself: it is copied to `artifacts/<host>-openbao-tls.crt`.
- `openbao_tls_mode: provided`: you give `openbao_tls_cert_src` and `openbao_tls_key_src` (paths on the controller, outside this repository) and set `openbao_tls_ca_file` to a CA bundle on the host so the role can check the result. Use this with an internal CA for anything beyond a test.

If a reload is given a certificate and key that do not belong together, OpenBao keeps serving the old certificate and the role fails on its health check.

### Package repository and signing key

apt verifies the repository metadata against OpenBao's public key, which is kept in the role (`roles/openbao/files/openbao-repo-key.asc`) and written inline into the sources file. It is not downloaded at run time, so a change of the trust anchor shows up in git review. Key `66D1 5FDD 8728 7219 C8E1  5478 D200 CD70 2853 E6D0`, published at <https://openbao.org/assets/openbao-gpg-pub-20240618.asc>.

To replace the key, download the new one from OpenBao's site, compare `gpg --show-keys --with-fingerprint <file>` with the project's published fingerprint, and check that it really signs the repository (`gpg --verify` of `https://pkgs.openbao.org/deb/dists/stable/InRelease`, in a temporary `--homedir`) before committing it.

### Upgrade

`openbao_version` is pinned (default `2.7.4`): every run installs exactly that version, so a new release in the repository never reaches a host by itself. To upgrade, raise `openbao_version` (`apt-cache madison openbao` lists what the repository has). The role installs that version, keeps your `openbao.hcl` and restarts OpenBao, which seals it. A version lower than the installed one is refused: apt does not downgrade.

### Backups

Raft snapshots must be backed up off the host (see [CLAUDE.md](CLAUDE.md)). That is not automated yet. By hand:

```bash
bao login                                  # a token allowed to read sys/storage/raft/snapshot
bao operator raft snapshot save /root/openbao-$(date +%F).snap
```

## Firewall

`tang_firewall_sources` and `openbao_firewall_sources` take CIDRs. With a non-empty list the roles add UFW allow rules for the Tang and the OpenBao API ports. They never enable UFW and never change its default policy, so an inactive firewall stays inactive. The Raft cluster port (8201) is not opened, as this is a single node.

## Not included yet

- Binding a LUKS volume with Clevis (the test VM has no encryption) and the early-boot networking for it
- Automated Raft snapshots and their off-box copy
- Audit devices, policies and auth methods in OpenBao (these need a token, so they belong to the Terraform step)
- Auto-unseal
- Kubernetes (External Secrets Operator and the OpenBao Kubernetes auth)

## Test VM notes

The test VM (192.168.88.210) must reach `archive.ubuntu.com` and `pkgs.openbao.org`. The roles warn when its clock is not synchronised, since certificate validity and tokens depend on it.
