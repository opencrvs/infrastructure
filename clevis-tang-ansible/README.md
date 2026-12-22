# Trust root: Tang + OpenBao

Ansible roles that set up the shared "trust root" described in [CLAUDE.md](CLAUDE.md): one standalone host running

- **Tang** for network-bound disk encryption (Clevis clients bind to it), and
- **OpenBao** (Raft storage, TLS) as the encrypted secret store, unsealed by itself (static seal, default) or by hand (Shamir), see [Auto-unseal](#auto-unseal-static-seal).

Nothing here touches Kubernetes, and the test VM has no disk encryption, so the Clevis side (binding a LUKS volume) is not part of these roles.

## Layout

| Path | What |
| --- | --- |
| `site.yml` | Tang, then OpenBao |
| `tang.yml`, `openbao.yml` | one role each (tags `tang`, `openbao`) |
| `tang-backup-keys.yml` | copies the Tang private keys to the controller, for the offline backup |
| `openbao-backup-seal-key.yml` | copies the OpenBao static seal key to the controller (only with `openbao_seal: static`) |
| `roles/tang`, `roles/openbao` | the roles; every setting is in `defaults/main.yml` |
| `inventory/test.yml` | the test VM (key auth only, no secrets) |
| `inventory/group_vars/trust_root.yml` | test-network firewall sources |
| `artifacts/` | output fetched from the host (git-ignored): public values (Tang thumbprint, OpenBao certificate) and, for the OpenBao static seal, **secrets** (`<host>/openbao-init.json` and the seal key), see [Auto-unseal](#auto-unseal-static-seal) |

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

**With the static seal (default) the role initializes a new OpenBao once**, see below. **With the Shamir seal it does neither initialize nor unseal:** the key shares must never pass through Ansible, so both steps are manual. At the end of a run the role reports whether OpenBao is not initialized, sealed, or ready.

### First start (Shamir seal)

With `openbao_seal: shamir`, on the host, once:

```bash
bao operator init -key-shares=5 -key-threshold=3
```

Store the 5 unseal key shares and the initial root token offline, with different people, and never in this repository or in a ticket. Then unseal (three different shares, one command each):

```bash
bao operator unseal
bao status
```

### Restarts seal it

With the Shamir seal (`openbao_seal: shamir`), OpenBao is sealed after every restart and has to be unsealed again by hand. The role restarts it when the configuration file or the package changes, and the run output says `SEALED` when that happened. Certificate changes only reload (SIGHUP) and do not seal. A run that changes nothing leaves an unsealed OpenBao alone. With the static seal a restart unseals by itself, see below.

### Auto-unseal (static seal)

`openbao_seal: static` makes OpenBao unseal itself at start with a 32-byte key (OpenBao's built-in `static` seal). It is the default; `openbao_seal: shamir` unseals by hand instead.

**What you trade.** Shamir needs several people to unseal. With the static seal, anyone who is root on the host can restart the service and get an unsealed OpenBao, and so can anyone who copies the disk when the key is not bound to a TPM2 chip. It removes the manual step after restarts, package upgrades and crashes. It does not help after a reboot of the root host if its disk is unlocked by hand (see [CLAUDE.md](CLAUDE.md)): that unlock still has to happen first. Do not choose it unless you accept this.

**Where the key lives.** The role makes the key on the host (`openssl rand 32`) and pipes it straight into `systemd-creds encrypt`. The result, `/etc/openbao/seal-static.cred` (mode 0600), is an encrypted systemd credential. A unit drop-in (`/etc/systemd/system/openbao.service.d/seal.conf`) loads it with `LoadCredentialEncrypted=`, so systemd decrypts it for the OpenBao service only, into `/run/credentials/openbao.service/` (memory). The plaintext key is never on the disk, in the Ansible output or on the controller. `openbao_seal_credential_protection` (default `auto`) chooses how it is encrypted: with a TPM2 chip the key is bound to it; without one it is encrypted with a key on the same disk (`/var/lib/systemd/credential.secret`) and the role warns, because that only keeps the key from showing up in a backup of `/etc`. The TPM2 binding is not tested here: the test VM has no TPM2 chip.

An existing credential is never replaced. A run that changes nothing leaves a running OpenBao alone.

**The key and the init output are saved as artifacts.** On a run with `openbao_init` (default: on with the static seal) the role

1. copies the seal key to the controller, then
2. initializes OpenBao once (`bao operator init -recovery-shares=5 -recovery-threshold=3`, set with `openbao_init_shares` and `openbao_init_threshold`) if it is not initialized, and
3. saves the output, the recovery keys and the root token.

Both go to `artifacts/<host>/` on the controller (`openbao_init_output_dir`, `openbao_seal_backup_dest`; the directory is mode 0700, the files 0600):

| File | Holds |
| --- | --- |
| `openbao-init.json` | recovery keys and root token (OpenBao's own JSON output) |
| `openbao-<openbao_seal_static_key_id>.b64` | the seal key, one line of base64 |

`artifacts/` is git-ignored, and both locations may only be outside this repository or inside that directory. The playbook is meant to run on the trust root host itself, never from a CI workflow, so the files stay on that machine. Nothing secret shows in the run output, not even with `-vvv` (tested): the tasks that handle the init output have `no_log`, and the seal key is only moved as a file, never printed. The server is only initialized after the key has been saved and the output location is known to be writable. An already initialized OpenBao is never touched. If `openbao-init.json` exists but OpenBao is not initialized, the run stops before initializing: move the old file away.

**These files are as sensitive as the vault.** The seal key, the recovery keys and the root token together give full access, and with the controller on the trust root host they sit next to the data. Copy them offline and remove them from the host. Without the seal key the data cannot be read, not even from Raft snapshots (a host rebuilt with a different key fails with `cipher: message authentication failed`). The recovery keys do not replace it. The seal key backup is refreshed on every run; `ansible-playbook openbao-backup-seal-key.yml` makes it on its own (for `openbao_init: false`), with `-e openbao_seal_backup_dest=` to choose another location.

**New host.**

```bash
ansible-playbook openbao.yml
```

That is all: the server is initialized and unsealed afterwards, and unseals itself after every restart. To initialize by hand instead, set `openbao_init: false` and run `bao operator init -recovery-shares=5 -recovery-threshold=3` on the host (and back up the key with the playbook above). The Shamir seal cannot use `openbao_init`: all key shares in one file would defeat the split.

**Existing Shamir vault.** This is a one-way migration. Do it in a maintenance window.

1. Take a Raft snapshot (see Backups below) and keep the Shamir key shares at hand.
2. `ansible-playbook openbao.yml` creates the key, adds the seal block and restarts OpenBao. The vault is sealed afterwards and the run says that the migration is PENDING. Further runs leave it alone until you finish step 4. The vault is already initialized, so there is no init output; the seal key is saved to `artifacts/<host>/` (with `openbao_init: false`: `ansible-playbook openbao-backup-seal-key.yml`).
3. Move the seal key file offline.
4. On the host: `bao operator unseal -migrate`, once per share until the threshold is reached. From now on OpenBao unseals itself, and the Shamir shares are the recovery keys.

**Rebuild a host from backups.** Restore the key and bring up a fresh OpenBao, then restore the snapshot:

```bash
ansible-playbook openbao.yml -e openbao_init_output_dir=/path/outside/this/repo/rebuild \
  -e openbao_seal_static_key_restore_file=/path/outside/this/repo/<host>/openbao-seal-key-1.b64
# on the host, with the root token from that new init output:
bao operator raft snapshot restore -force /path/to/snapshot
```

The new OpenBao has to be initialized before a snapshot can be restored, which the run does; the output goes to a separate directory so that it does not meet the old `openbao-init.json` (the run refuses to replace it). After the restore the vault answers to the original root token (tested) and unseals itself after restarts; the new init output was only a stepping stone. Keep `openbao_seal_static_key_id` as it was. The role only restores the key when the host has none; if the host has OpenBao data but no key, it refuses to make a new one.

**Things to know.**

- The key is read when OpenBao starts. Rotating it means a restart, and the role does not rotate keys yet (OpenBao supports n-1 rotation with `previous_key`, not wired up here).
- Going back to Shamir is not done by the role (it refuses `openbao_seal: shamir` once the key exists). OpenBao's documentation describes it as a seal migration by hand: mark the seal block `disabled = "true"`, restart and run `bao operator unseal -migrate` with the recovery keys. Not tested here.
- OpenBao refuses to start when the seal block is missing but its data is sealed with the key, so never remove the block by hand.
- `bao operator seal` does not hold: the next restart unseals again. To lock a vault out in an incident, stop the service.
- After an API seal, OpenBao's documentation says recovery key shares are what `bao operator unseal` takes. Not tested to the end here.
- The systemd start limit of the packaged unit (3 starts in 60 seconds) applies; `systemctl reset-failed openbao` clears it.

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
- Rotation of the static seal key and an automated way back to Shamir (see Auto-unseal), and TPM2 binding of the seal key (untested)
- Kubernetes (External Secrets Operator and the OpenBao Kubernetes auth)

## Test VM notes

The test VM (192.168.88.210) must reach `archive.ubuntu.com` and `pkgs.openbao.org`. The roles warn when its clock is not synchronised, since certificate validity and tokens depend on it. It is a Raspberry Pi 4 without a TPM2 chip, so the seal key would be bound to the disk only; its OpenBao is initialized with the Shamir seal.
