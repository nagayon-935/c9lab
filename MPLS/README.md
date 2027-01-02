# MPLS (LDP) + L3VPN ラボ

Cisco XRd で、**LDP による MPLS 転送** と、その上の **L3VPN (MP-BGP VPNv4)** を確認するラボです。
`SR-MPLS-L3VPN` と OS もコアの物理構成も同じなので、LDP と Segment Routing の比較にも使えます。

## トポロジー

```
 CE-01 (CUST-A) ──┐        P-01 ─────── P-03        ┌── CE-02 (CUST-A)
                   \      / │             │ \      /
                    PE-01   │             │   PE-02
                   /      \ │             │ /      \
 CE-03 (CUST-B) ──┘        P-02 ─────── P-04        └── CE-04 (CUST-B)
```

| ノード | OS | 役割 | Loopback | ラベル範囲 |
|---|---|---|---|---|
| PE-01 | Cisco XRd 25.4.1 | PE | 10.0.0.1 | 101000–101999 |
| PE-02 | Cisco XRd 25.4.1 | PE | 10.0.0.2 | 102000–102999 |
| P-01 〜 P-04 | Cisco XRd 25.4.1 | P | 10.0.0.11 〜 14 | 111000–114999（1000 刻み） |
| CE-01 〜 CE-04 | FRR 10.5.1 | CE | — | — |

ラベル範囲をルーターごとに分けているので、ラベルの値を見ればどのルーターが割り当てたか分かります。

### アドレス

| 区間 | サブネット |
|---|---|
| PE-01–P-01 / PE-01–P-02 | 10.1.1.0/30 / 10.1.2.0/30 |
| P-01–P-02 / P-01–P-03 | 10.1.3.0/30 / 10.1.4.0/30 |
| P-02–P-04 / P-03–P-04 | 10.1.5.0/30 / 10.1.6.0/30 |
| P-03–PE-02 / P-04–PE-02 | 10.1.7.0/30 / 10.1.8.0/30 |
| PE-01–CE / PE-02–CE | 172.16.1.0/30 / 172.16.2.0/30（両 VRF で同じアドレス） |

## プロトコル構成

- **IGP**: OSPF area 0
- **ラベル配布**: LDP。`mpls ldp auto-config` で OSPF の全インターフェースに適用し、`mpls ldp sync` で LDP 確立前の経路利用を防止
- **VPN**: PE-01 と PE-02 の iBGP (AS65000) で VPNv4 を交換
- **PE–CE**: eBGP

| VRF | RT | CE の AS | LAN | 確認できること |
|---|---|---|---|---|
| CUST-A | 65000:100 | 65011 / 65012 | 192.168.1.0/24, 192.168.2.0/24 | 基本の L3VPN |
| CUST-B | 65000:200 | 65020（両拠点で同じ） | CUST-A と**同じ** | アドレス重複の分離、`as-override` |

## 使い方

```bash
sudo containerlab deploy -t mpls.clab.yml
ssh clab@PE-01                  # XRd: clab / clab@123
docker exec -it CE-01 vtysh     # FRR
sudo containerlab destroy -t mpls.clab.yml --cleanup
```

起動から CE 間の疎通まで 3〜4 分かかります。XRd の BGP は、確立後に約 2 分待ってから best path を決めます。

## 検証結果

### 1. ラベルスタック

CE-01 から CE-02 への ping を P-01 の入口でキャプチャした結果です。

```
MPLS (label 111008, ttl 63) (label 102011, [S], ttl 63) IP 192.168.1.1 > 192.168.2.1: ICMP echo request
```

- 外側の 111008 は、P-01 が PE-02 (10.0.0.2) 宛てに割り当てた LDP ラベル
- 内側の 102011 は、PE-02 が割り当てた VPN ラベル

ラベルの値は、割り当て範囲の中で起動のたびに変わることがあります。

出口側の P-03 では、外側のラベルが外れています (PHP)。

```
MPLS (label 102011, [S], ttl 61) IP 192.168.1.1 > 192.168.2.1: ICMP echo request
```

### 2. ECMP

```
PE-01# show cef vrf CUST-A 192.168.2.0/24
     next hop 10.1.1.2/32 GigabitEthernet0/0/0/1 labels imposed {111008 102011}
     next hop 10.1.2.2/32 GigabitEthernet0/0/0/2 labels imposed {112001 102011}
```

### 3. VRF の分離と as-override

- CE-01 から 192.168.2.1 宛ての ping は CE-02 に、CE-03 からの ping は CE-04 にだけ届く（宛先アドレスは同じ）
- CE-03 では AS_PATH が `65000 65000` になり、自 AS (65020) が置き換わるためループ判定されない

```
CE-03# show ip bgp
 *>  192.168.2.0/24   172.16.1.1      0 65000 65000 i
```

### 4. 障害時の切り替え

CE-01 から 0.1 秒間隔で ping しながら、P-01 の Gi0/0/0/1 と Gi0/0/0/3 を shutdown しました。

```
100 packets transmitted, 99 packets received, 1% packet loss
```

## 確認コマンド

```bash
show ospf neighbor
show mpls ldp neighbor brief
show mpls ldp igp sync
show mpls forwarding
show bgp vpnv4 unicast
show route vrf CUST-A
show cef vrf CUST-A 192.168.2.0/24
```

```bash
# CE 間の疎通（送信元は LAN 側）
docker exec CE-01 ping -I 192.168.1.1 192.168.2.1
docker exec CE-03 ping -I 192.168.1.1 192.168.2.1
```

## 参考資料

- [containerlab: Cisco XRd](https://containerlab.dev/manual/kinds/xrd)
