# 06 — Fixing IPv6 MAC Address Leaks for MyAnonamouse (MAM)

## Symptom & Root Cause

MyAnonamouse (MAM) displays the warning:

> **"We have detected that you are leaking your MAC address via IPv6"**

When Linux uses SLAAC with legacy **EUI-64** address generation (`addr_gen_mode=0`), it embeds the physical NIC's 48-bit MAC address into the lower 64 bits of both link-local (`fe80::`) and global (`2xxx::`) IPv6 addresses by splitting the MAC, inserting **`ff:fe`** in the middle, and flipping the 7th (U/L) bit:

- Example for Samsung 550P5C Realtek RTL8168e MAC `50:b7:c3:66:c6:79`:
  - `50` (`0101 0000`) → flip bit 7 → `52` (`0101 0010`)
  - EUI-64 interface identifier: **`52b7:c3ff:fe66:c679`**
- Every remote site, tracker, and peer sees that permanent hardware ID in your IPv6 address.

---

## Choosing the Right Fix (Comparison)

| Approach | Hides MAC (`ff:fe`)? | Same IPv6 Across Reboots? | MAM Session / Tracker Risk | Notes for Samsung 550P5C |
|---|---|---|---|---|
| **RFC 7217 `stable-privacy`** (`addr-gen-mode=stable-privacy` in NetworkManager, `addr_gen_mode=2` + local `stable_secret` in `ifupdown`, or `addr_gen_mode=3` kernel random secret) | **Yes** | Yes (NM / `mode=2`); per-boot (`mode=3`) | **Lowest** — IP stays stable while connected | **Recommended.** Works natively on Debian 13 with static IPv4 (`192.168.2.107/24`) and Tailscale untouched. |
| **RFC 4941 Temporary Privacy Extensions** (`use_tempaddr=2`) | Yes (outbound) | **No** — rotates periodically | **High** — rotating outbound IPv6 causes MAM session/host-key IP mismatches unless Dynamic Seedbox API tracks every rotation | **Avoid** on a 24/7 tracker server. Keep `use_tempaddr=0`. |
| **qBittorrent IPv4-only binding** (`192.168.2.107` or interface IPv4) | **Yes** (for torrent traffic) | N/A (uses IPv4) | **None** — eliminates IPv6 tracker announces entirely | Good **defense-in-depth** alongside host RFC 7217, especially if your ISP IPv6 prefix rotates or you don't need IPv6 peers. Does **not** fix browser/curl leaks unless host IPv6 is also fixed. |

---

## Step 1 — Identify Which Network Stack Owns the NIC

This repository pins both `ifupdown` and `network-manager` during GNOME purge (see [03 — Troubleshooting Index](03-troubleshooting-index.md)). Check which daemon **actually** manages the wired Realtek interface before editing anything:

```bash
# 1. Inspect current IPv6 addresses and check for EUI-64 (ff:fe) / MAC leak
ip -6 addr show
ip -6 addr show | grep -iE 'ff:fe|52b7:c3ff:fe66:c679'

# 2. Identify active network manager & interface name
ip -4 addr show | grep 192.168.2.107
nmcli device status 2>/dev/null || true
systemctl is-active NetworkManager systemd-networkd networking 2>/dev/null || true
cat /etc/network/interfaces 2>/dev/null || true
```

> **Blind-boot safety invariant (Samsung 550P5C has NO BIOS/GRUB video):**
> Keep a **Tailscale SSH** session open as a second channel alongside LAN SSH (`192.168.2.107`) before modifying any network config. **Never** run `nmcli con up`, `networkctl reconfigure`, or restart `networking` without an automatic **timed rollback guard** (see Step 3) — even a minor typo can drop both LAN and Tailscale SSH simultaneously.

---

## Step 2 — Deploy the Base `sysctl` Baseline (Zero Secrets)

Copy [`systemd/99-ipv6-stable-privacy.conf`](../systemd/99-ipv6-stable-privacy.conf) to the server to enforce `use_tempaddr = 0` and default `addr_gen_mode = 3` (RFC 7217 random secret, no hardcoded secret in git):

```bash
sudo install -m 0644 systemd/99-ipv6-stable-privacy.conf /etc/sysctl.d/99-ipv6-stable-privacy.conf
sudo sysctl --system
```

> **Important Debian 13 caveat:** `net.ipv6.conf.default.*` only affects **newly created** interfaces, and the kernel explicitly refuses writes to `net.ipv6.conf.all.stable_secret`. Always configure your **active network manager** natively below so it survives reboots and doesn't overwrite `addr_gen_mode`.

---

## Step 3 — Configure Your Active Network Stack

Follow **only the section matching Step 1**.

### Option A: NetworkManager (Recommended if active)

NetworkManager automatically derives and stores a persistent RFC 7217 secret locally (no secret in git, same non-MAC IPv6 across reboots):

```bash
# Find the exact connection profile name for your wired interface
nmcli -t -f NAME,DEVICE,TYPE con show --active

# Record current values for rollback
nmcli -g ipv6.addr-gen-mode,ipv6.ip6-privacy con show "<CONNECTION_NAME>"

# Arm a 120-second automatic rollback BEFORE reconnecting the interface
# (cancel it with `sudo systemctl stop nm-ipv6-rollback.timer` once SSH is verified!)
sudo systemd-run --unit=nm-ipv6-rollback --on-active=120 \
  /bin/sh -c 'nmcli con mod "<CONNECTION_NAME>" ipv6.addr-gen-mode default ipv6.ip6-privacy -1 && nmcli con up "<CONNECTION_NAME>"'

# Set stable-privacy (no MAC leak) and keep IPv4 (192.168.2.107/24) untouched
sudo nmcli con mod "<CONNECTION_NAME>" ipv6.addr-gen-mode stable-privacy
sudo nmcli con mod "<CONNECTION_NAME>" ipv6.ip6-privacy 0

# Enforce default for any future profiles
sudo tee /etc/NetworkManager/conf.d/99-ipv6-stable-privacy.conf >/dev/null <<'EOF'
[connection]
ipv6.addr-gen-mode=stable-privacy
ipv6.ip6-privacy=0
EOF

# Reapply profile; if SSH drops, nm-ipv6-rollback reverts automatically in 120s
sudo nmcli con up "<CONNECTION_NAME>"

# Once BOTH LAN SSH (192.168.2.107) and Tailscale SSH are confirmed working:
sudo systemctl stop nm-ipv6-rollback.timer
```

### Option B: `ifupdown` (`/etc/network/interfaces`)

If `networking.service` manages the wired interface (`<IFACE>`, e.g., `enp3s0`), generate a **local-only** 128-bit `stable_secret` formatted as an IPv6 address (never commit it to git!) and apply it in `pre-up`:

```bash
# 1. Generate a local secret file readable only by root (mode 0600)
sudo sh -c 'openssl rand -hex 16 | sed "s/.\{4\}/&:/g; s/:$//" > /etc/ipv6-stable-secret'
sudo chmod 0600 /etc/ipv6-stable-secret
cat /etc/ipv6-stable-secret   # Format: xxxx:xxxx:xxxx:xxxx:xxxx:xxxx:xxxx:xxxx
```

Add these lines inside the existing `iface <IFACE> inet6 auto` stanza in `/etc/network/interfaces` (do **not** touch the `inet static` `192.168.2.107/24` stanza). Redirect stdin directly into `/proc/sys/` so the secret never appears in process arguments (`ps`) or `sysctl -w` stdout:

```text
iface <IFACE> inet6 auto
    pre-up /sbin/sysctl -q -w net.ipv6.conf.$IFACE.use_tempaddr=0
    pre-up /bin/sh -c 'cat /etc/ipv6-stable-secret > /proc/sys/net/ipv6/conf/$IFACE/stable_secret'
    pre-up /sbin/sysctl -q -w net.ipv6.conf.$IFACE.addr_gen_mode=2
```

*(Simpler alternative if you don't need the exact same IPv6 suffix across reboots: omit `stable_secret` and use `addr_gen_mode=3`.)*

Schedule a timed rollback **before** restarting `networking` or applying live (or apply cleanly via a planned reboot after verifying syntax):

```bash
# Back up current file & verify syntax first
sudo cp -a /etc/network/interfaces /etc/network/interfaces.pre-ipv6
sudo ifquery --list

# Arm a 120-second rollback before touching the live interface
sudo systemd-run --unit=ifup-ipv6-rollback --on-active=120 \
  /bin/sh -c 'cp -a /etc/network/interfaces.pre-ipv6 /etc/network/interfaces && systemctl restart networking'

# Apply only after rollback timer is armed, then cancel once SSH is confirmed:
# sudo systemctl stop ifup-ipv6-rollback.timer
```

### Option C: `systemd-networkd`

In the existing `.network` file under `/etc/systemd/network/`, set **both** link-local generation mode and global SLAAC `[IPv6AcceptRA]` `Token=prefixstable` (setting `IPv6LinkLocalAddressGenerationMode=stable-privacy` alone leaves global SLAAC addresses on EUI-64!):

```ini
[Network]
IPv6LinkLocalAddressGenerationMode=stable-privacy
IPv6PrivacyExtensions=no

[IPv6AcceptRA]
Token=prefixstable
```

Arm a 120-second rollback timer before reconfiguring the live interface:

```bash
sudo cp -a /etc/systemd/network/<FILE>.network /etc/systemd/network/<FILE>.network.pre-ipv6
sudo systemd-run --unit=networkd-ipv6-rollback --on-active=120 \
  /bin/sh -c 'cp -a /etc/systemd/network/<FILE>.network.pre-ipv6 /etc/systemd/network/<FILE>.network && networkctl reload && networkctl reconfigure <IFACE>'
sudo networkctl reload && sudo networkctl reconfigure <IFACE>

# Once BOTH LAN SSH (192.168.2.107) and Tailscale SSH are confirmed working:
sudo systemctl stop networkd-ipv6-rollback.timer
```

---

## Step 4 — Optional Defense-in-Depth: Bind qBittorrent to IPv4 Only

If you do not need IPv6 BitTorrent peers on MAM, bind qBittorrent explicitly to your static IPv4 (`192.168.2.107`):

- **WebUI:** `Tools → Options → Advanced → Optional IP address to bind to:` select **`192.168.2.107`** (and keep Network interface set to your wired NIC if configured).
- **Result:** All tracker announces and peer connections originate strictly from IPv4 (`192.168.2.107` / WAN IPv4), eliminating any risk of IPv6 MAC leaks or IPv6 prefix-rotation mismatches with MAM's tracker.

---

## Step 5 — Verification Checklist

Run these commands after applying the change:

```bash
# 1. Confirm NO IPv6 address contains EUI-64 (ff:fe) or the NIC MAC suffix
#    (uses Python ipaddress so compressed/expanded IPv6 forms cannot slip past grep)
ip -6 addr show
ip -6 -j addr show | python3 -c '
import ipaddress, json, sys
MAC = "50:b7:c3:66:c6:79".lower().split(":")
eui64 = ((int(MAC[0], 16) ^ 0x02) << 56) | (int(MAC[1], 16) << 48) | (int(MAC[2], 16) << 40) | (0xfffe << 24) | (int(MAC[3], 16) << 16) | (int(MAC[4], 16) << 8) | int(MAC[5], 16)
leaks = []
for iface in json.load(sys.stdin):
    for info in iface.get("addr_info", []):
        if info.get("family") != "inet6":
            continue
        addr = ipaddress.IPv6Address(info["local"])
        if addr.is_loopback:
            continue
        iid = int(addr) & ((1 << 64) - 1)
        if iid == eui64 or ((iid >> 24) & 0xffff) == 0xfffe:
            leaks.append((iface["ifname"], str(addr)))
if leaks:
    print("FAIL: EUI-64/MAC leak detected:", leaks)
    sys.exit(1)
print("OK: no EUI-64 or NIC MAC suffix in any IPv6 address")
'

# 2. Confirm sysctl values on the active interface
sysctl net.ipv6.conf.default.addr_gen_mode net.ipv6.conf.all.use_tempaddr net.ipv6.conf.default.use_tempaddr
sysctl net.ipv6.conf.<IFACE>.addr_gen_mode net.ipv6.conf.<IFACE>.use_tempaddr

# 3. Confirm static IPv4, SSH, and Tailscale are still healthy (check each explicitly)
ip -4 addr show | grep -F '192.168.2.107'
tailscale status | head -n 5
for s in ssh tailscaled qbittorrent-nox; do
  systemctl is-active --quiet "$s" && echo "OK: $s active" || echo "INACTIVE: $s"
done

# 4. Confirm outbound IPv6 (if enabled) does NOT contain EUI-64 / ff:fe
curl -6 -sS --max-time 5 https://api64.ipify.org | python3 -c '
import ipaddress, sys
raw = sys.stdin.read().strip()
if not raw:
    print("INFO: no outbound IPv6 returned")
    sys.exit(0)
addr = ipaddress.IPv6Address(raw)
iid = int(addr) & ((1 << 64) - 1)
if ((iid >> 24) & 0xffff) == 0xfffe:
    print(f"FAIL: outbound IPv6 leaks EUI-64: {addr}")
    sys.exit(1)
print(f"OK: outbound IPv6 has no ff:fe: {addr}")
'

# 5. Re-check MAM:
#    - Log in to MyAnonamouse and verify the MAC-leak warning clears.
#    - Check qBittorrent tracker status for active MAM torrents ("Working").
#    - Confirm your old EUI-64 address is no longer listed in active sessions.
```

> **If an old `ff:fe` address lingers temporarily:** After switching `addr_gen_mode` live, wait for the old address lifetime to expire or reboot once (only after confirming `192.168.2.107/24` and SSH/Tailscale survived). On reboot, only the new RFC 7217 non-MAC IPv6 address will be generated.
