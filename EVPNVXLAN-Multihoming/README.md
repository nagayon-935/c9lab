# EVPN-VXLAN with Centralized Anycast Gateway (All-Active)

このプロジェクトは、Arista cEOS と FRR (Linux) を組み合わせた EVPN-VXLAN ファブリックの検証環境です。
特に、**集中型エニーキャストゲートウェイ (Centralized Anycast Gateway)** を 2 台のノードで **All-Active** に構成し、冗長性と負荷分散（ECMP）を両立させています。

## ネットワーク構成図
![Topology Diagram](./images/EVPNVXLAN-Multihoming.svg)

## ネットワークパラメータ

### コントロールプレーン / アンダーレイ
| カテゴリ | ノード名 | AS番号 | Loopback0 (RID) | Anycast VTEP | 役割 / 備考 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Spine** | RT-S-01 | 65110 | 10.1.254.11 | - | BGP EVPN RR / Underlay Hub |
| **Spine** | RT-S-02 | 65110 | 10.1.254.12 | - | BGP EVPN RR / Underlay Hub |
| **Leaf** | RT-L-01 | 65121 | 10.1.254.21 | - | ESI Multihoming (ESI: ...0809) |
| **Leaf** | RT-L-02 | 65122 | 10.1.254.22 | - | ESI Multihoming (ESI: ...0809) |
| **Leaf** | RT-L-03 | 65123 | 10.1.254.23 | - | FRR Node (VNI 1010) |
| **Leaf** | RT-L-04 | 65124 | 10.1.254.24 | - | FRR Node (VNI 1020) |
| **Gateway** | RT-GW-01 | 65130 | 10.1.254.31 | 10.1.254.30 | Centralized Anycast GW (All-Active) |
| **Gateway** | RT-GW-02 | 65130 | 10.1.254.32 | 10.1.254.30 | Centralized Anycast GW (All-Active) |

### データプレーン (Anycast GW & Servers)
| ノード名 | インターフェース | IPアドレス | MACアドレス | 備考 |
| :--- | :--- | :--- | :--- | :--- |
| **Anycast GW** | Vlan 10/20 | .254 | aa:bb:cc:00:02:54 | Virtual IP/MAC |
| **SV-01** | bond0 | 192.168.10.1/24 | aa:bb:cc:10:11:11 | VLAN 10 (Untagged) |
| **SV-02** | eth1.10 | 192.168.10.10/24 | aa:bb:cc:10:11:10 | VLAN 10 (Tagged) |
| **SV-03** | eth1.20 | 192.168.20.1/24 | aa:bb:cc:10:22:01 | VLAN 20 (Tagged) |

## 主要な技術的特徴

### 1. Anycast VTEP (Shared VTEP IP)
集中型ゲートウェイを 2 台構成にすると、通常の個別 VTEP では BUM トラフィック（ARP 等）が両方のゲートウェイに届き、パケットの重複（Duplicate/DUP!）が発生します。
本環境では、**Anycast VTEP** 方式を採用することでこれを解決しています。
- **共有 IP**: `10.1.254.30/32` を RT-GW-01 と RT-GW-02 の `Loopback1` に設定。
- **動作原理**: Leaf からゲートウェイへの通信は論理的に 1 つの VTEP IP 宛てとなり、Spine における ECMP によって物理的にどちらか一方のゲートウェイにのみパケットが届きます。これにより、ゲートウェイからの応答の重複を排除しつつ All-Active な冗長性を実現しています。
- **固定 ARP**: 2 台のゲートウェイは IP と MAC も共有しているため、片方が出した ARP の問い合わせへの返事が、ECMP の振り分けでもう片方に届くことがあります。その場合は通信できないので、両方にサーバー 3 台の ARP を固定で入れています。サーバーを追加したり MAC を変えたりするときは、RT-GW-01 と RT-GW-02 の `arp` の行も直してください。

### SV-01 宛ての重複を防ぐ設定

FRR の RT-L-03 は、そのままでは ESI マルチホーミングされた SV-01 の MAC を VXLAN の転送表に入れられません。フレームは RT-L-01 と RT-L-02 の両方へフラッディングされ、SV-01 に 2 つ届きます。次の 2 つの設定で防いでいます。

| 設定 | 場所 | 理由 |
|---|---|---|
| `disable-ead-evi-rx` | RT-L-03 | cEOS は EAD per-ES 経路しか送らず、FRR は標準では EAD per-EVI 経路も待つため、転送先の VTEP が登録されない |
| `mac address-table static` と `redistribute static` | RT-L-01、RT-L-02 | 検証環境のカーネル (6.8.0-149) は、複数の転送先を持つ動的なエントリを `A nexthop fdb cannot be dynamic` と拒否する。固定の MAC (sticky) として広告すると、静的なエントリとして登録できる |

SV-01 の MAC アドレスを変えるときは、RT-L-01、RT-L-02、RT-GW-01、RT-GW-02 の `aabb.cc10.1111` も変えてください。

### 2. Port-Channel (LACP) over Multi-Chassis
Gateway と Spine の間は Port-Channel (LACP) で接続されています。
- Spine 側で GW-01 用と GW-02 用に個別の Port-Channel ID を割り当てることで、対向機器の誤認を防止しています。

### 3. FRR/Linux EVPN Bridge 構成
Linux ノード (`RT-L-03, 04`) では、`vlan_filtering 1` 有効のブリッジを使用しています。
- VNI デバイスと物理サブインターフェースを適切な VLAN ID にマッピングし、Zebra (FRR) がカーネルの FDB/Flood List を正しく制御できるように構成されています。

## 検証済みシナリオ
- [x] 同一 VNI 内の L2 疎通 (SV-01 <-> SV-02。重複なし)
- [x] 集中型ゲートウェイ経由の Inter-VLAN ルーティング (SV-01 <-> SV-03)
- [x] ゲートウェイ宛ての通信でのパケット重複の解消 (Anycast VTEP)
- [x] RT-L-01 の SV-01 側リンクの停止と復旧 (0.2 秒間隔の ping 125 回で損失なし)
- [x] BGP Unnumbered によるアンダーレイの自動構成

## 使い方
1. Containerlab でデプロイ:
   ```bash
   sudo clab deploy -t EVPNVXLAN-Multihoming.clab.yml
   ```
2. 疎通確認 (SV-01 から Gateway への Ping):
   ```bash
   docker exec SV-01 ping 192.168.10.254
   ```
3. 疎通確認 (Inter-VLAN):
   ```bash
   docker exec SV-01 ping 192.168.20.1
   ```

## 監視付きで動かす

[monitoring-kit](../monitoring-kit/) で、Grafana の画面とアラートを付けられます。機器の設定と元のトポロジは変わりません。

```bash
sudo clab deploy -t EVPNVXLAN-Multihoming.mon.clab.yml
```

- Grafana: <http://localhost:3000> (ログイン不要、閲覧専用)
- Prometheus: <http://localhost:9090>

どちらもラボを動かすホストの `127.0.0.1` だけで待ち受けるので、手元の PC から見るときはポートを転送します。`EVPNVXLAN-Monitoring` とは機器名とポートが重なるため、同時には起動できません。

| 画面 | 見るもの |
|---|---|
| 1. 全体 | 異常の件数、トポロジ図の上の通信量、アラート、ログ |
| 2. アンダーレイ | リンク、Port-Channel、BGP、BFD、ECMP、VTEP 間の損失率 |
| 3. オーバーレイ | VTEP の組と VNI ごとの通信量、EVPN、サーバー間の損失率 |
| 4. 機器の詳細 | 1 台ごとのポート、BGP、ログ |

`RT-GW-01` と `RT-GW-02` は VTEP のアドレスを共有するので、オーバーレイの図では `RT-GW-01/02` という 1 つの VTEP として表示します。

### Port-Channel の正常な状態

| Port-Channel | 正常な状態 |
|---|---|
| Gateway の Po1 | 片方の Spine 側だけが使用中で、もう片方は待機。別々の Spine にまたがるので、LACP が 1 台だけを選ぶ |
| SV-01 の bond0 | 2 本とも使用中。RT-L-01 と RT-L-02 が同じ LACP system-id を使い、1 つの相手として動く |

- どちらの Spine が使用中になるかは、起動のたびに変わります。
- 待機側の Spine との BGP も「待機」と表示し、断には数えません。
- アンダーレイの図では、リンクの付け根の小さな枠 (`Po1・Et1` など) がメンバーの状態です。緑は使用中、青は待機、赤は断です。

### 切り替わりを試す

RT-GW-01 の Ethernet1 (RT-S-01 側) が使用中のときの例です。RT-S-02 側が使用中なら、`RT-S-02` で実行します。

```bash
docker exec RT-S-01 Cli -p15 -c $'configure\ninterface Ethernet5\nshutdown'
docker exec RT-S-01 Cli -p15 -c $'configure\ninterface Ethernet5\nno shutdown'
```

待機側が使用中に変わり、「Port-Channel の予備がない」のアラートが出ます。両方の Gateway を同時に切り替えた試験では、Port-Channel は約 2 秒で切り替わりましたが、BGP を張り直すため、VLAN をまたぐ通信は約 20 秒止まりました。

### 作り直す

`monitoring/` と `EVPNVXLAN-Multihoming.mon.clab.yml` は生成物なので、直接編集しません。トポロジ、機器の設定、`monitoring.yml` を変えたら作り直します。

```bash
../monitoring-kit/generate.py . --reload   # 起動中のラボにも反映する
```

### 注意

- Spine の BFD は「断」と表示されます。RT-L-03 と RT-L-04 (FRR) で `bfdd` が無効なためで、アラートは出ず、通信にも影響しません。
- FRR のログは集めません。
- アンダーレイの図の部品は、起動時にインターネットから取得します。つながらない環境では、この図だけ表示されません。
