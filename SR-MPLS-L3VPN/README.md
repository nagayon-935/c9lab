# SR-MPLS L3VPN ラボ

Cisco XRd で、**IS-IS による SR-MPLS**、**TI-LFA**、**SR-TE ポリシー** と、その上の **L3VPN** を確認するラボです。
LDP も RSVP-TE も使いません。同じ物理構成の `MPLS` ラボ（LDP 版）と比較できます。

## トポロジー

数字は IS-IS のメトリックです。

```
 CE-01 (CUST-A) ──┐      P-01 ───10─── P-03      ┌── CE-02 (CUST-A)
                   \  10/ │              │ \10  /
                    PE-01 15            15  PE-02
                   /  20\ │              │ /20  \
 CE-03 (CUST-B) ──┘      P-02 ───20─── P-04      └── CE-04 (CUST-B)
```

| VRF | 経路 | 決め方 |
|---|---|---|
| CUST-A | PE-01 → **P-01 → P-03** → PE-02 | IGP の最短経路（メトリック 30） |
| CUST-B | PE-01 → **P-02 → P-04** → PE-02 | SR-TE ポリシー（color 100） |

| ノード | OS | 役割 | Loopback | Prefix-SID |
|---|---|---|---|---|
| PE-01 | Cisco XRd 25.4.1 | PE | 10.0.0.1 | 16001 |
| PE-02 | Cisco XRd 25.4.1 | PE | 10.0.0.2 | 16002 |
| P-01 〜 P-04 | Cisco XRd 25.4.1 | P | 10.0.0.11 〜 14 | 16011 〜 16014 |
| CE-01 〜 CE-04 | FRR 10.5.1 | CE | — | — |

SRGB は全ルーター共通で 16000–23999 です。コアと PE–CE のアドレスは `MPLS` ラボと同じです。

## プロトコル構成

- **IGP**: IS-IS Level-2（IPv4）、`segment-routing mpls`
- **保護**: 全リンクに TI-LFA
- **VPN**: PE 間の iBGP (AS65000) で VPNv4 を交換
- **PE–CE**: eBGP

| VRF | RT | CE の AS | LAN |
|---|---|---|---|
| CUST-A | 65000:100 | 65011 / 65012 | 192.168.1.0/24, 192.168.2.0/24 |
| CUST-B | 65000:200 | 65020（両拠点で同じ。`as-override` を使用） | CUST-A と**同じ** |

### CUST-B を SR-TE に載せる仕組み

1. 送り出し側の PE が、VRF の export policy で color 100 を付けて広告する

   ```
   vrf CUST-B
    address-family ipv4 unicast
     export route-policy SET-COLOR-100
   ```

2. 受け取った PE に、color 100 と next-hop が一致するポリシーがあると、自動でそこへ転送する

   ```
   segment-routing
    traffic-eng
     segment-list VIA-LOWER-PATH
      index 10 mpls label 16012
      index 20 mpls label 16014
      index 30 mpls label 16002
     !
     policy LOWER-PATH
      color 100 end-point ipv4 10.0.0.2
      candidate-paths
       preference 100
        explicit segment-list VIA-LOWER-PATH
   ```

## 使い方

```bash
sudo containerlab deploy -t sr-mpls-l3vpn.clab.yml
ssh clab@PE-01                  # XRd: clab / clab@123
docker exec -it CE-01 vtysh     # FRR
sudo containerlab destroy -t sr-mpls-l3vpn.clab.yml --cleanup
```

起動から CE 間の疎通まで 2〜3 分かかります。SR-TE ポリシーはさらに遅く、`Operational: up` になる前の CUST-B は IGP の経路を通ります。

## 検証結果

### 1. ラベルスタックと経路

CE-01 → CE-02 (CUST-A) と CE-03 → CE-04 (CUST-B) の ping をキャプチャした結果です。

```
CUST-A  P-01 入口: MPLS (label 16002) (label 24004, [S]) IP 192.168.1.1 > 192.168.2.1
        P-03 出口: MPLS (label 24004, [S])               IP 192.168.1.1 > 192.168.2.1

CUST-B  P-02 入口: MPLS (label 16014) (label 16002) (label 24005, [S]) IP 192.168.1.1 > 192.168.2.1
        P-04 出口: MPLS (label 24005, [S])                             IP 192.168.1.1 > 192.168.2.1
```

- CUST-A の外側ラベルは、宛先 PE の Prefix-SID 1 つだけです。
- CUST-B には経由地の SID が積まれています。最初の 16012 は隣の P-02 宛てなので、送信前に外れます (PHP)。
- 2 つの VRF は同じアドレスを使っていますが、ping はそれぞれの相手にだけ届きます。

### 2. SR-TE ポリシー

```
PE-01# show segment-routing traffic-eng policy
Color: 100, End-point: 10.0.0.2
    Admin: up  Operational: up
          SID[0]: 16012
          SID[1]: 16014
          SID[2]: 16002
    Binding SID: 24007
```

### 3. TI-LFA の予備経路

```
P-01# show isis fast-reroute 10.0.0.2/32 detail
L2 10.0.0.2/32 [20/115] Label: 16002
     via 10.1.4.2, GigabitEthernet0/0/0/3, P-03
       Backup path: TI-LFA (link), via 10.1.3.2, GigabitEthernet0/0/0/2 P-02, Metric: 55
         P node: P-04.00 [10.0.0.14], Label: 16014
         Prefix label: 16002
```

P-02 にそのまま渡すとループするおそれがあるため、P-04 の SID (16014) を積んで迂回します。

### 4. 障害時の切り替え

CE-01 から 0.1 秒間隔で ping しながら、P-01 の Gi0/0/0/3（P-03 向き）を shutdown しました。

```
100 packets transmitted, 99 packets received, 1% packet loss
```

## 確認コマンド

```bash
show isis neighbors
show isis segment-routing label table
show mpls forwarding
show isis fast-reroute 10.0.0.2/32 detail
show segment-routing traffic-eng policy
show bgp vpnv4 unicast
show cef vrf CUST-A 192.168.2.0/24
show cef vrf CUST-B 192.168.2.0/24
```

```bash
# CE 間の疎通（送信元は LAN 側）
docker exec CE-01 ping -I 192.168.1.1 192.168.2.1
docker exec CE-03 ping -I 192.168.1.1 192.168.2.1
```

## 参考資料

- [Cisco: Segment Routing Command Reference (NCS 5500)](https://bxin.cisco.com/c/en/us/td/docs/iosxr/ncs5500/segment-routing/b-segment-routing-cr-ncs5500.pdf)
- [Cisco: SR-TE Explicit-Path Policy with EVPN VPWS](https://cisco.com/c/en/us/support/docs/multiprotocol-label-switching-mpls/multiprotocol-label-switching-mpls/217945-sample-design-and-configuration-examples.html)
- [containerlab: Cisco XRd](https://containerlab.dev/manual/kinds/xrd)
