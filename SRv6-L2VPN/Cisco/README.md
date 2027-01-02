# Cisco SRv6 L2VPN (E-LINE/VPWS)

Cisco XRd 25.4.1 を使用した SRv6 L2VPN (EVPN-VPWS) の検証用環境です。

## 構成

全ノードが Cisco XRd です。IGP は IS-IS Level-1、BGP は AS65100 の iBGP です。

| ノード | 役割 | Loopback | SRv6 Locator (`L2VPN`) |
|---|---|---|---|
| PE-01 | PE | 1:1:1::1 | cafe:57:1::/48 |
| P-01 | P / Route Reflector | 2:2:2::2 | cafe:57:2::/48 |
| PE-02 | PE | 3:3:3::3 | cafe:57:3::/48 |
| CE-01 | CE | — | — (VLAN 100: 100.100.100.1/24) |
| CE-02 | CE | — | — (VLAN 100: 100.100.100.2/24) |

## トポロジー図

![Topology](./images/SRv6-L2VPN.svg)

CE-01 – PE-01 – P-01 – PE-02 – CE-02 の一直線の構成で、CE 間の VLAN 100 を L2 でつなぎます。

## 使用されているSRv6機能

- **SRv6 uSID (NEXT-C-SID)**: `format usid-f3216` を使用。
- **Locator**: `micro-segment behavior unode psp-usd` (uN。uSID における End 機能に相当)。
- **Service**: EVPN-VPWS (E-LINE) over SRv6。
- **Endpoint Behavior**: 
    - `uDX2` (`End.DX2` の uSID 版): VPWS の終端に使用。

## SRv6 設定の解説

本構成では、Cisco IOS-XR における標準的な SRv6 uSID (micro-segment) 設定を採用しています。

1.  **uSID 形式の定義**: `segment-routing srv6` 配下で `format usid-f3216` を指定し、32bit のブロックと 16bit の ID を持つ uSID 形式を使用します。
2.  **Locator の設定**: PE と P に `locator L2VPN` を定義し、`micro-segment behavior unode psp-usd` を指定することで、uSID ベースのパケット転送を有効にしています。
3.  **IGP (ISIS) での広報**: `router isis` 内で `segment-routing srv6` を有効にし、定義した Locator を IGP でアドバタイズします。これにより、各ノードが他のノードの SID への経路を学習します。
4.  **L2VPN (EVPN) との統合**: `l2vpn xconnect` の `neighbor evpn evi 100 target 100 source 100 segment-routing srv6` と、`evpn segment-routing srv6 locator L2VPN` により、従来の MPLS ではなく SRv6 カプセル化を使用して L2 フレームを転送します。

## 確認用コマンド集

デプロイ後に以下のコマンドで状態を確認できます。XRd 25.4.1 で動作を確認しました。

```bash
# SRv6 Locator の状態確認
show segment-routing srv6 locator

# SID テーブルの確認 (uN, uA, uDX2)
show segment-routing srv6 sid

# EVPN VPWS (EVI) の状態確認
show evpn evi vpn-id 100 detail

# BGP EVPN ルートの確認
show bgp l2vpn evpn

# Xconnect の状態確認 (ST がすべて UP なら正常)
show l2vpn xconnect
```

CE 間の疎通は、CE-01 で確認します。

```bash
ping 100.100.100.2
```

## デプロイ

```bash
sudo containerlab deploy -t spec.clab.yml
ssh clab@PE-01                  # 全ノード共通: clab / clab@123
sudo containerlab destroy -t spec.clab.yml --cleanup
```

起動から CE 間の疎通まで 3〜4 分かかります。
