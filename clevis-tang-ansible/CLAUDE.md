# Clevis + Tang + OpenBao: handoff from a Claude chat

Start here. This file is loaded automatically when Claude Code runs in this folder.

## Goal

- LUKS disk encryption with Clevis + Tang (network-bound disk encryption).
- OpenBao as an encrypted key-value store for Kubernetes secrets.
- Bootstrap a small shared "trust root" once by script/Ansible on a standalone server, then provision each environment against it.

## Current task

Write an Ansible project for step 1 of the rollout: Tang + Clevis on a test VM.

- Test VM: 192.168.88.210, user `adskyiproger` for Tang and OpenBao setup.
- Use SSH key auth (the user sets up the key). Never store passwords or other secrets in this repo.
- OS and disk layout on test VM don't have encryption and this exercise don't include encryption setup
- Keep it idempotent. Suggested roles: `tang`, later `openbao`.
- At this point we don't touch Kubernetes part

## Decisions so far

Board with the full diagram: https://claude.ai/artifact/MLoB2fEbj9tiuiMAz1Gz1f

- Trust root: one standalone host runs a single Tang instance and OpenBao.
- Tang is stateless. Keys are backed up offline; restoring them on a new host recovers it. Rotation: new key, rebind clients, retire the old one.
- The root host's own disk can't use its own Tang: TPM2 plus a passphrase, unlocked by hand after a reboot.
- OpenBao: Raft storage, TLS, initialized once, Raft snapshots backed up off-box. Unseal by hand with Shamir keys (fine for a root this small). A YubiKey or HSM (PKCS#11) can auto-unseal but becomes a permanent dependency.
- Each environment node: LUKS + Clevis with a Tang pin bound to the verified Tang thumbprint (not trust on first use). A recovery passphrase slot is the fallback when Tang is down; keep it in OpenBao and offline.
- Kubernetes: External Secrets Operator reads from OpenBao. Optional: etcd encryption at rest via KMS v2 and the transit engine.

## Gotchas

- Tang is a single point of failure for boot: start it first after an outage and keep the passphrase fallback.
- Split prod and non-prod trust roots to limit blast radius.
- Test recovery first: passphrase slot, Tang restore from the offline keys, manual unseal.
- Keep the shared OpenBao outside any cluster it serves.

## Rollout order

1. Tang + Clevis on a test VM (current step)
2. OpenBao with manual unseal
3. Script both, idempotent
4. Dev environment, end to end
5. Prod, with its own trust root

## Diagram

Text copy of the whiteboard (Mermaid, renders on GitHub and in most Markdown viewers). The board stays the source of truth: https://claude.ai/artifact/MLoB2fEbj9tiuiMAz1Gz1f

```mermaid
flowchart LR
  subgraph root["Trust root: standalone host, bootstrapped once by script"]
    tang["Tang (single instance)<br/>stateless, keys backed up offline<br/>rotate: new key, rebind, retire old"]
    bao["OpenBao: shared secrets<br/>Raft storage, TLS, initialized once<br/>Raft snapshots backed up off-box<br/>unseal by hand with Shamir keys"]
  end
  subgraph env["Each environment: provisioned by IaC"]
    node["Node: LUKS + Clevis<br/>Tang pin unlocks at boot<br/>passphrase slot is the fallback"]
    k8s["Kubernetes cluster<br/>External Secrets Operator reads<br/>OpenBao KV v2 via Kubernetes auth"]
  end
  tang -->|unlocks disk at boot| node
  bao -->|synced secrets| k8s
```

Notes on the board, next to the blocks above:

- Root host disk can't use its own Tang: TPM2 plus a passphrase, unlocked by hand after a reboot.
- Provisioning with IaC: format LUKS at install, bind Clevis to the verified Tang thumbprint, add a recovery passphrase slot (in OpenBao and offline), set up early-boot networking.
- Per environment in OpenBao (Terraform): KV v2 mount at `env/NAME/`, policies, Kubernetes auth role. Optional: etcd encryption at rest via KMS v2 and the transit engine.
