# BGP Community ラボ

ISP (AS65000) が **コミュニティを使って顧客に経路制御を提供する** 構成のラボです。
顧客は自分の経路にコミュニティを付けるだけで、優先度、広告先、破棄 (RTBH) を ISP に指示できます。

## トポロジー

```
   TRANSIT-01 (AS65100)          PEER-01 (AS65200)
            \                     /
             └───── ISP-03 ──────┘
                   /      \             AS65000
              ISP-01 ──── ISP-02        (OSPF + iBGP フルメッシュ)
                   \      /
                   CUST-01 (AS65010, 2 本接続)
```

| ノード | OS | AS | Loopback / 経路 | 役割 |
|---|---|---|---|---|
| ISP-01 | Arista cEOS 4.34.1F | 65000 | 10.0.0.1 | 顧客収容（主系） |
| ISP-02 | Cisco XRd 25.4.1 | 65000 | 10.0.0.2 | 顧客収容（副系） |
| ISP-03 | FRR 10.5.1 | 65000 | 10.0.0.3 | トランジットとピアの接続 |
| CUST-01 | FRR 10.5.1 | 65010 | 203.0.113.0/24 | 顧客 |
| TRANSIT-01 | FRR 10.5.1 | 65100 | 198.51.100.0/24 | 上位 ISP |
| PEER-01 | FRR 10.5.1 | 65200 | 198.18.0.0/24 | ピア |

## コミュニティ設計

### 顧客が付けるもの

| コミュニティ | 種類 | ISP の動作 |
|---|---|---|
| `65000:120` / `65000:80` | standard | local-preference を 120 / 80 にする |
| `no-export` | well-known | AS65000 の外に出さない |
| `65535:666`（blackhole） | well-known | /32 宛ての通信を破棄する |
| `65000:0:<AS>` | large | その AS に広告しない |
| `65000:3:<AS>` | large | その AS への広告で 3 回プリペンドする |

### ISP が内部で付けるもの

| コミュニティ | 意味 |
|---|---|
| `65000:1:1` | 顧客から学習 |
| `65000:1:2` | ピアから学習 |
| `65000:1:3` | トランジットから学習 |

ISP-03 は `65000:1:1` が付いた経路だけを外部に広告するので、ピアとトランジットの間を中継することはありません。
広告時には large community の `65000:*:*` を削除し、内部の情報を外に出しません。

> standard community は削除しません。そのため、顧客が付けた `65000:120` は TRANSIT-01 と PEER-01 にも見えます。

### CUST-01 の広告

| プレフィックス | 付けるコミュニティ | 目的 |
|---|---|---|
| 203.0.113.0/24 | ISP-01 に `65000:120`、ISP-02 に `65000:80`、両方に `65000:3:65100` | 主系と副系の指定、トランジット向けプリペンド |
| 203.0.113.0/25 | `no-export` | AS65000 内だけで使う |
| 203.0.113.128/25 | `65000:0:65200` | ピアには広告しない |
| 203.0.113.66/32 | `blackhole` | 攻撃を受けているホスト宛てを破棄 |

## RTBH の仕組み

1. ISP-01 / ISP-02 が `blackhole` 付きの /32 を受けると、next-hop を 192.0.2.1 に変え、`no-export` を加える
2. ISP の全ルーターには、192.0.2.1 を破棄する静的経路がある
3. そのため、攻撃の通信は入口の ISP-03 で破棄される

iBGP で `next-hop-self` を使うと、この next-hop が上書きされ、入口で破棄できません。
そのため `next-hop-self` は使わず、外部リンクを OSPF の passive インターフェースとして広告しています。

## 使い方

```bash
sudo containerlab deploy -t bgp-community.clab.yml
ssh admin@ISP-01                # cEOS: admin / admin
ssh clab@ISP-02                 # XRd: clab / clab@123
docker exec -it ISP-03 vtysh    # FRR
sudo containerlab destroy -t bgp-community.clab.yml --cleanup
```

ISP-02 (XRd) が経路を選び始めるまで、起動から数分かかります。

## 検証結果

### 1. 外部から見える経路

```
TRANSIT-01# show bgp ipv4 unicast
 *>  203.0.113.0/24   172.16.3.1     0 65000 65000 65000 65000 65010 i   ← 3 回プリペンド
 *>  203.0.113.128/25 172.16.3.1     0 65000 65010 i

PEER-01# show bgp ipv4 unicast
 *>  203.0.113.0/24   172.16.4.1     0 65000 65010 i
```

- 203.0.113.0/25 (`no-export`) は、どちらにも届かない
- 203.0.113.128/25 は、トランジットだけに届く

### 2. local-preference による主系と副系

```
ISP-02# show bgp ipv4 unicast
*>i203.0.113.0/24     172.16.1.2     0    120      0 65010 i   ← ISP-01 経由
*                     172.16.2.2     0     80      0 65010 i   ← 自分の直結
```

ISP-02 は顧客と直結していますが、ISP-01 経由を選びます。

CUST-01 と ISP-01 の間のリンクを落とすと、ISP-02 経由に切り替わり、通信は続きます。

```
ISP-03# show bgp ipv4 unicast
 *>i 203.0.113.0/24   172.16.2.2     0     80      0 65010 i
```

### 3. RTBH

TRANSIT-01 から ping した結果です。

| 宛先 | blackhole 広告あり | 広告なし |
|---|---|---|
| 203.0.113.66 | 届かない（100% ロス） | 届く |
| 203.0.113.1 | 届く | — |

```
ISP-03# show ip route 203.0.113.66/32
    192.0.2.1 (recursive), weight 1
  *   unreachable (blackhole), weight 1
```

## 確認コマンド

```bash
# コミュニティを含めて表示
docker exec ISP-03 vtysh -c 'show bgp ipv4 unicast 203.0.113.0/24'

# RTBH を止める
docker exec CUST-01 vtysh -c 'conf t' -c 'router bgp 65010' \
  -c 'address-family ipv4 unicast' -c 'no network 203.0.113.66/32'

# 到達性
docker exec TRANSIT-01 ping -I 198.51.100.1 203.0.113.66
```

## 参考資料

- [RFC 1997: BGP Communities Attribute](https://www.rfc-editor.org/rfc/rfc1997.txt)
- [RFC 7999: BLACKHOLE Community](https://www.rfc-editor.org/rfc/rfc7999.txt)
- [RFC 8092: BGP Large Communities Attribute](https://www.rfc-editor.org/rfc/rfc8092.txt)
- [FRRouting: BGP](https://docs.frrouting.org/en/latest/bgp.html)
