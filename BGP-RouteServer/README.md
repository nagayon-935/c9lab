# BGP Route Server Validation Lab

This laboratory setup validates a BGP Route Server (RS) deployment using **containerlab**. A BGP Route Server simplifies peering at Internet Exchange Points (IXPs) by centralizing eBGP peering sessions. Rather than configuring a full mesh of $N \times (N-1) / 2$ sessions between clients, clients peer only with the Route Server ($N$ sessions).

The primary roles of the Route Server are:
1. **AS-Path Transparency:** The Route Server does not prepend its own Autonomous System Number (ASN) to the BGP `AS_PATH` attribute.
2. **Next-Hop Transparency:** The Route Server does not modify the BGP `NEXT_HOP` attribute of advertised routes, meaning routes forwarded to other clients retain the original client's next-hop IP.

---

## Peering LAN & AS Allocations

All routers are connected to a shared L2 segment emulated by a Linux container acting as a Layer 2 Switch (`ixp-sw`) running a Linux bridge. Peering is done on the subnet `192.168.100.0/24` (IPv4) and `2001:db8:100::/64` (IPv6).

| Node Name | Node Type (OS) | Peering IP (IPv4) | Peering IP (IPv6) | ASN | Loopback (IPv4) | Loopback (IPv6) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **rs01** | Arista (cEOS) | `192.168.100.254` | `2001:db8:100::254` | `65000` | `10.0.0.254` | `fc00:0::254` |
| **client-iosxr** | Cisco (IOS-XR) | `192.168.100.1` | `2001:db8:100::1` | `65001` | `10.0.0.1` | `fc00:0::1` |
| **client-frr** | FRRouting (FRR) | `192.168.100.2` | `2001:db8:100::2` | `65002` | `10.0.0.2` | `fc00:0::2` |
| **client-arista**| Arista (cEOS) | `192.168.100.3` | `2001:db8:100::3` | `65003` | `10.0.0.3` | `fc00:0::3` |
| **client-srl** | Nokia (SR-Linux)| `192.168.100.4` | `2001:db8:100::4` | `65004` | `10.0.0.4` | `fc00:0::4` |

---

## 1. Deploying the Lab

From the `BGP-RouteServer` folder, run containerlab to deploy the topology:

```bash
sudo containerlab deploy -t bgp-routeserver.clab.yml
```

To destroy the lab when finished:

```bash
sudo containerlab destroy -t bgp-routeserver.clab.yml --cleanup
```

---

## 2. Verification Steps

Once deployed, the routers will exchange BGP updates. You can execute commands inside the container namespaces to verify the routing status.

### A. Check Peering Status on Route Server (`rs01`)

Verify that the Route Server has successfully established BGP sessions with all four clients:

**IPv4 Peering Status:**
```bash
docker exec -it clab-bgp-routeserver-rs01 Cli -c "show ip bgp summary"
```

**IPv6 Peering Status:**
```bash
docker exec -it clab-bgp-routeserver-rs01 Cli -c "show ipv6 bgp summary"
```

*Expected output: You should see 4 active peerings with state `Established` for both IPv4 and IPv6.*

---

### B. Verify Route Server Behavior (AS-Path & Next-Hop Transparency)

To confirm the Route Server functions correctly, inspect the routing table of one of the clients (e.g., `client-arista`).

#### IPv4 Verification
Check the IPv4 BGP table on `client-arista`:
```bash
docker exec -it clab-bgp-routeserver-client-arista Cli -c "show ip bgp"
```

*Observe the routes for the other clients:*
* For `10.0.0.1/32` (originated by `client-iosxr` in AS 65001):
  * **Next Hop:** `192.168.100.1` (direct IP of `client-iosxr`, **not** the Route Server IP `192.168.100.254`).
  * **AS Path:** `65001` (the Route Server ASN `65000` is **not** prepended).
* For `10.0.0.2/32` (originated by `client-frr` in AS 65002):
  * **Next Hop:** `192.168.100.2`
  * **AS Path:** `65002`

#### IPv6 Verification
Check the IPv6 BGP table on `client-arista`:
```bash
docker exec -it clab-bgp-routeserver-client-arista Cli -c "show ipv6 bgp"
```

*Expected results:*
* For `fc00:0::1/128` (from `client-iosxr`): Next Hop is `2001:db8:100::1`, AS Path is `65001`.

---

### C. Verify Client-Specific Settings (`enforce-first-as`)

Because the Route Server does not prepend its own AS, Route Server Clients receive routing updates where the first AS in the AS_PATH is different from the peer AS (which is AS `65000`). By default, many routers will discard such updates.

The configurations in this lab have explicitly disabled this check:
* **IOS-XR:** `bgp enforce-first-as disable`
* **FRR:** `no bgp enforce-first-as`
* **Arista:** `no bgp enforce-first-as`
* **SR-Linux:** SR-Linux does not enforce this by default, allowing seamless Route Server peering.

---

### D. Verify Connectivity

From any client, you should be able to ping the loopbacks of other clients. For example, test connectivity from `client-frr` to `client-iosxr`:

**IPv4 Ping:**
```bash
docker exec -it clab-bgp-routeserver-client-frr ping -c 3 10.0.0.1
```

**IPv6 Ping:**
```bash
docker exec -it clab-bgp-routeserver-client-frr ping6 -c 3 fc00:0::1
```
