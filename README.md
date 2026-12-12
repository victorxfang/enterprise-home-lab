# Enterprise Home Lab

[![CI](https://github.com/victorxfang/enterprise-home-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/victorxfang/enterprise-home-lab/actions/workflows/ci.yml)
![Proxmox VE 9](https://img.shields.io/badge/Proxmox%20VE-9.3-E57000)
![Docker Compose](https://img.shields.io/badge/Docker%20Compose-services-2496ED)
![Tailscale](https://img.shields.io/badge/remote%20access-Tailscale-242424)
[![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey)](LICENSE)

A self-hosted virtualization lab running on a repurposed laptop. I use it to run real services 24/7 and to practise system administration, monitoring, backup and security work the way it is done in a small company. This repository documents the build and holds the code I wrote for it.

## Goals

- Run production-style services (web app, game servers, bots) in isolated containers on one host.
- Reach everything remotely without opening ports to the internet.
- See host and service health at a glance, on the laptop's own screen and from any browser.
- Back up every guest so a bad update can be rolled back.
- Grow it into a small enterprise environment: Windows domain, segmented network, and attack/detection exercises.

## Scope

| In scope | Out of scope |
| --- | --- |
| Single Proxmox VE node, LXC containers, Docker Compose stacks | Multi-node clustering and HA |
| Private remote access over Tailscale | Public port forwarding |
| Host and service monitoring dashboard (code in this repo) | Long-term metric storage (Prometheus/Grafana) |
| Snapshot backups of all guests | Off-site backup (see roadmap) |

## Architecture

```mermaid
flowchart LR
    subgraph Remote["Remote devices"]
        phone["Phone / laptop<br/>(Tailscale client)"]
    end
    subgraph Host["Proxmox VE 9.3 host — Intel i7-1255U, 16 GB RAM, NVMe"]
        direction TB
        dash["pve-dashboard<br/>Python, port 8099"]
        kiosk["Kiosk: cage + Chromium<br/>on built-in screen"]
        ts0["tailscaled"]
        subgraph vmbr0["Linux bridge vmbr0 (LAN /24)"]
            ct100["CT 100 services<br/>2 vCPU / 2 GB<br/>Docker Compose: web app (live + test),<br/>2 Discord bots, Tailscale sidecar"]
            ct101["CT 101 minecraft<br/>6 vCPU / 8 GB<br/>Minecraft server, native install"]
            ct102["CT 102 games<br/>2 vCPU / 2 GB<br/>Docker Compose: RomM + MariaDB,<br/>Tailscale sidecar"]
        end
        backup[("vzdump snapshots<br/>zstd, local storage")]
    end
    phone -- WireGuard via Tailscale --> ts0
    phone -- Tailscale sidecars --> ct100 & ct102
    kiosk --> dash
    dash -- "pvesh, /proc, /sys,<br/>TCP port checks" --> ct100 & ct101 & ct102
    ct100 & ct101 & ct102 -. snapshot backup .-> backup
```

## Technologies

| Area | Tools |
| --- | --- |
| Virtualization | Proxmox VE 9.3 (Debian 13), LXC containers, Linux bridge networking |
| Containers | Docker, Docker Compose |
| Remote access | Tailscale (WireGuard) on the host and as per-stack sidecars |
| Service management | systemd units, journald logging |
| Monitoring | Custom Python dashboard (`dashboard/`), smartctl, hwmon sensors read from sysfs |
| Backup | vzdump in snapshot mode, zstd compression, retention policy |
| Access | SSH with Ed25519 keys |

## What runs in the lab

| Guest | Resources | Workload |
| --- | --- | --- |
| CT 100 `services` | 2 vCPU, 2 GB | Docker Compose: a multiplayer web app (live and test instances from the same image), two Discord bots including [discord-availability-bot](https://github.com/victorxfang/discord-availability-bot), and a Tailscale sidecar |
| CT 101 `minecraft` | 6 vCPU, 8 GB | Minecraft server installed natively (no Docker) |
| CT 102 `games` | 2 vCPU, 2 GB | Docker Compose: RomM with a MariaDB backend and a Tailscale sidecar |

Containers instead of full VMs keep the memory overhead low enough to run all of this on 16 GB.

## Monitoring dashboard

![Live dashboard on the lab host: host metrics, temperatures, storage health, power, and per-container status](docs/images/dashboard.png)

*Captured from the running host. LAN and Tailscale identifiers are masked.*

`dashboard/` is a dependency-free Python service that I wrote to watch the host. It runs as a systemd unit and is shown full-screen on the laptop's built-in display through a Wayland kiosk (cage + Chromium), so the server doubles as its own status panel.

**It reports:** CPU load, frequency and temperatures, memory and swap, fan speeds, battery and AC state, bridge throughput, every guest's CPU/RAM/disk with TCP checks on its service ports, storage and thin-pool usage, NVMe SMART health and wear, pending updates, last backup result and Tailscale status.

**How it works:**

- Three collector threads poll at different rates: 2 s for live metrics from `/proc` and `/sys`, 10 s for guest and storage data from the Proxmox API (`pvesh`), and 10 min for SMART, updates and backups. The web page only reads a cached snapshot, so many viewers cost nothing extra.
- The display name, host addresses, service checks and the API token live in a gitignored `config.json`. Only [`config.example.json`](dashboard/config.example.json) is committed, and CI fails if a private LAN address is ever committed.
- The only state-changing endpoint turns the laptop screen on or off (`POST /api/display/on|off`). It is open to loopback, for the kiosk and the `pve-screen` CLI. Remote callers must send the token in `X-Auth-Token`, which is compared in constant time, and the page asks for it once.
- Failures are logged to journald instead of being silently swallowed. Missing sensors are tolerated, so the dashboard degrades gracefully on other hardware.

### Run the tests

```powershell
python -m unittest discover -s dashboard/tests -v
```

The 11 tests cover the `/proc` parsers, config loading, the token check, and a real HTTP server instance (routing, 404s, authorized and rejected screen toggles). CI runs them on Python 3.11 and 3.13, the system Pythons of Proxmox VE 8 and 9.

### Deploy

```sh
cd dashboard
cp config.example.json config.json   # set your guests, ports and a token
PVE_HOST=root@<proxmox-host> PVE_KEY=~/.ssh/<key> sh deploy.sh
```

## Backups

A vzdump job backs up all guests in snapshot mode, without downtime, with zstd compression and a keep-last retention policy. The dashboard shows the result and time of the last run.

## Security considerations

- No inbound ports are forwarded from the internet; remote access goes through Tailscale's WireGuard tunnels.
- Each Docker stack that needs remote access has its own Tailscale sidecar, so access can be granted per service instead of to the whole LAN.
- The dashboard is read-only apart from the screen toggle, which is protected as described above.
- Known gap: SSH on the host still permits password logins for root. Hardening it (key-only, no root password login) is the next item on the roadmap.

## Roadmap

- [x] Proxmox host, LXC guests, Docker Compose stacks, Tailscale access
- [x] Monitoring dashboard with tests and CI
- [x] Snapshot backups of all guests
- [ ] SSH hardening on the host: key-only authentication, no root password login
- [ ] Off-host backup copy (external disk or Proxmox Backup Server)
- [ ] Windows Server 2019 domain: Active Directory, DNS, DHCP, Group Policy, plus PowerShell scripts for onboarding and offboarding
- [ ] Enterprise network design in Cisco Packet Tracer: VLANs, subnetting plan, inter-VLAN routing, ACLs, with topology and verification screenshots
- [ ] Attack and detection exercises against the lab domain (password spraying, Kerberoasting, LLMNR poisoning), feeding a separate SOC lab

## Lessons learned

- **LXC over VMs** made the difference between fitting the workload in 16 GB or not.
- **Sidecar networking** (Tailscale per Compose stack) is cleaner than routing the whole LAN through one exit node.
- **Silent `except: pass` blocks hide real problems.** The first version of the dashboard swallowed every error. Logging each failure to journald made sensor and API issues visible immediately.

## License

MIT
