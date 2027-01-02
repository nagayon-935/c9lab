# マルチキャスト (PIM-SM / SSM / Anycast-RP) ラボ

**PIM-SM の共有ツリーと SPT**、**SSM (IGMPv3)**、**Anycast-RP + MSDP**、**IGMP snooping**、障害時の切り替えを、1 つのトポロジーで確認するラボです。

## トポロジー

```
              RP-01 ─────────── RP-02        Anycast-RP 10.0.0.100 (MSDP)
                │              /     \
 SRC-01 ─┐      │             /       \
         ├─ FHR-01 ────── LHR-01    LHR-02
 SRC-02 ─┘      │            │         │ │
                │            └─ SW-01 ─┘ │
                │              /    \    │
                │          RCV-01  RCV-02│
                └────────────────────────┘
```

| ノード | OS | 役割 | Loopback |
|---|---|---|---|
| FHR-01 | Arista cEOS 4.34.1F | 送信元側のルーター (First Hop Router) | 10.0.0.1 |
| RP-01 | Arista cEOS 4.34.1F | RP | 10.0.0.11、10.0.0.100 |
| RP-02 | FRR 10.5.1 | RP | 10.0.0.12、10.0.0.100 |
| LHR-01 | Arista cEOS 4.34.1F | 受信側のルーター (Last Hop Router)、IGMP Querier | 10.0.0.21 |
| LHR-02 | Arista cEOS 4.34.1F | 受信側のルーター、PIM DR | 10.0.0.22 |
| SW-01 | Arista cEOS 4.34.1F | L2 スイッチ (IGMP snooping) | — |
| SRC-01 / SRC-02 | netshoot | 送信元 192.168.1.10 / 192.168.2.10 | — |
| RCV-01 / RCV-02 | netshoot | 受信者 192.168.10.11 / .12 | — |

### アドレスと OSPF コスト

| 区間 | サブネット | コスト |
|---|---|---|
| FHR-01–RP-01 | 10.1.1.0/30 | 10 |
| RP-01–RP-02 | 10.1.2.0/30 | 10 |
| RP-02–LHR-01 / RP-02–LHR-02 | 10.1.3.0/30 / 10.1.4.0/30 | 15 |
| FHR-01–LHR-01 / FHR-01–LHR-02 | 10.1.5.0/30 / 10.1.6.0/30 | 10 |
| 受信側 LAN | 192.168.10.0/24 | 10（cEOS の基準帯域から自動計算） |

このコストにより、2 つのツリーは別の経路を通ります。

- 共有ツリー (RP 経由): FHR-01 → RP-01 → RP-02 → LHR-02（ルーター 4 台、受信 TTL 60）
- SPT (最短経路): FHR-01 → LHR-02（ルーター 2 台、受信 TTL 62）

## グループの使い分け

| グループ | 方式 | 動作 |
|---|---|---|
| 239.1.1.0/24 など | ASM | 共有ツリーで受け始め、すぐ SPT に切り替わる |
| 239.2.2.0/24 | ASM | LHR で `spt threshold infinity` を設定。共有ツリーのまま |
| 232.0.0.0/8 | SSM | RP を使わず、最初から SPT |

## 使い方

```bash
sudo containerlab deploy -t multicast.clab.yml
ssh admin@LHR-02                # cEOS: admin / admin
docker exec -it RP-02 vtysh     # FRR
sudo containerlab destroy -t multicast.clab.yml --cleanup
```

デプロイが終わってから MSDP の確立まで 20 秒ほどかかります。

ホストには送受信ツール `mcast`（`tools/mcast.py`）が入っています。受信側は TTL が変わった時点と損失を表示します。

```bash
docker exec -it RCV-01 mcast recv 239.1.1.1                    # (*,G) で参加
docker exec -it RCV-01 mcast recv 232.1.1.1 -s 192.168.1.10    # (S,G) で参加
docker exec -it SRC-01 mcast send 239.1.1.1                    # 毎秒 10 パケット。Ctrl-C で停止
```

## 検証結果

### 1. 共有ツリーから SPT への切り替え

```
RCV-01# mcast recv 239.1.1.1
   4.01s  from 192.168.1.10  seq 0  ttl 60      <- RP 経由
   4.12s  from 192.168.1.10  seq 1  ttl 62      <- FHR-01 から直接
```

239.2.2.1 では TTL が 60 のまま変わりません。LHR-02 の入力インターフェースも違います。

```
LHR-02# show ip mroute
239.1.1.1
  192.168.1.10, flags: SRP
    Incoming interface: Ethernet2     <- FHR-01 側
239.2.2.1
  192.168.1.10, flags: PE
    Incoming interface: Ethernet1     <- RP-02 側
```

デプロイ直後の最初の送信では、先頭の 3 パケット（0.3 秒）が届きませんでした。

### 2. Register と Register-Stop

RP-01 の eth1 でのキャプチャです。FHR-01 は最初のパケットを RP にユニキャストで送ります。

```
10.1.1.1 > 10.0.0.100: PIMv2, Register
10.0.0.100 > 10.1.1.1: PIMv2, Register Stop
```

### 3. Anycast-RP と MSDP

送信元は RP-01 に登録され、受信側の Join は RP-02 に届きます。RP-02 は MSDP の SA で送信元を知ります。

```
RP-02# show ip msdp sa
Source                     Group               RP  Local  SPT    Uptime
192.168.1.10           239.1.1.1        10.0.0.11      n    y  00:02:09
```

### 4. SSM は送信元を選べる

SRC-01 と SRC-02 から同時に 232.1.1.1 へ送り、RCV-01 は SRC-01 だけを指定しました。SRC-02 の分は FHR-01 で止まり、RCV-01 のリンクには流れません。

```
FHR-01# show ip mroute
232.1.1.1
  192.168.1.10   Outgoing interface list: Ethernet3
  192.168.2.10   (出力インターフェースなし)
```

### 5. IGMP snooping

```
SW-01# show ip igmp snooping groups
10    239.1.1.1        Et3          <- RCV-01
10    239.2.2.1        Et4          <- RCV-02
10    *                Et1, Et2     <- ルーター
```

RCV-02 でキャプチャしても、RCV-01 だけが参加した 239.1.1.1 と 232.1.1.1 は見えません。

### 6. DR と Querier は別のルーター

同じ LAN でも選び方が逆です。優先度が同じなら、PIM DR は IP アドレスが大きい LHR-02 (.2)、IGMP Querier は小さい LHR-01 (.1) になります。LAN に流すのは DR だけです。

### 7. 障害時の切り替え

毎秒 10 パケットを流しながら測りました。障害は約 17 秒（DR は約 19 秒）続けています。DR は最終設定で 3 回、RP-02 は 2 回、ほかは 1 回の結果なので、秒数は目安です。

| 障害 | グループ | 障害時の途切れ | 復旧時の途切れ |
|---|---|---|---|
| RP-01 の全リンク断 | SPT / SSM | なし | なし |
| | 共有ツリー | 0.3 秒 | 0.8 秒 |
| RP-02 の全リンク断 | SPT / SSM | なし | なし |
| | 共有ツリー | 5.3〜5.4 秒 | 0.3〜0.4 秒 |
| FHR-01–LHR-02 のリンク断 | SPT / SSM | 0.2〜0.3 秒 | 0.2 秒 |
| | 共有ツリー | なし | なし |
| DR (LHR-02) の LAN 側断 | すべて | 12.6〜15.8 秒 | 約 1〜10 秒 |
| FHR-01 の全コアリンク断 | すべて | 障害中は不通 | リンク復旧から約 10 秒で再開。共有ツリーは直後にもう一度 4.5 秒途切れる |

- SPT に切り替わった後は、RP が止まっても通信は続きます。
- RP-01 の停止中に SRC-02 が送信を始めても届きます。FHR-01 の Register が、同じアドレスを持つ RP-02 に届くためです (Anycast-RP)。
- 送信元は FHR-01 にしかつながっていないので、FHR-01 は冗長化されていません。

#### DR の切り替え時間

- **障害時**は PIM hello の保持時間で決まります。このラボでは LAN 側の hello を 5 秒（保持 17.5 秒）に縮めています。既定の 30 秒では、最大 105 秒かかる計算です。
- **復旧時**にも途切れます。LHR-02 はすぐ DR に戻りますが、どのグループに受信者がいるかを忘れているので、IGMP query への応答が集まるまで流せません。

復旧時の途切れは、次の設定で縮めています。

| 設定 | 復旧時の途切れ |
|---|---|
| なし | 22〜23 秒 |
| SW-01 のポートに `spanning-tree portfast edge` | 4.5〜17 秒 |
| 上に加えて、LHR の IGMP 最大応答時間を 1 秒、起動時の query を 2 秒間隔で 3 回 | 約 1〜10 秒 |

```bash
# RP-02 の障害と復旧
docker exec RP-02 sh -c 'for i in 1 2 3; do ip link set eth$i down; done'
docker exec RP-02 sh -c 'for i in 1 2 3; do ip link set eth$i up; done'

# DR の障害と復旧
docker exec SW-01 Cli -p15 -c $'configure\ninterface Ethernet2\nshutdown'
docker exec SW-01 Cli -p15 -c $'configure\ninterface Ethernet2\nno shutdown'
```

## 注意点

- **cEOS の転送方式**: cEOS 4.34.1F は `router multicast` に `software-forwarding sfe` が必要です。`kernel` では `show ip mroute` は正常でも、パケットが転送されませんでした。変更の反映には再起動が必要です。
- **LHR に FRR を使わない理由**: FRR 10.5.1 を LHR-02 にすると、RP-02 の障害後に既存の (\*,G) が古い経路を指したままになり、共有ツリーの通信が戻りませんでした。受信者が参加し直すと届きます。

## 確認コマンド

```bash
# cEOS
show ip mroute
show ip pim neighbor
show ip pim interface
show ip igmp groups
show ip msdp summary
show ip igmp snooping groups

# FRR (RP-02)
docker exec RP-02 vtysh -c 'show ip mroute'
docker exec RP-02 vtysh -c 'show ip msdp sa'
docker exec RP-02 vtysh -c 'show ip pim upstream'
```

## 参考資料

- [RFC 7761: PIM Sparse Mode](https://www.rfc-editor.org/rfc/rfc7761.txt)
- [RFC 4607: Source-Specific Multicast for IP](https://www.rfc-editor.org/rfc/rfc4607.txt)
- [RFC 3446: Anycast RP using PIM and MSDP](https://www.rfc-editor.org/rfc/rfc3446.txt)
- [FRRouting: PIM](https://docs.frrouting.org/en/latest/pim.html)
