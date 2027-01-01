# BGP Confederation ラボ

AS65000 を 3 つのサブ AS に分けた **BGP コンフェデレーション (RFC 5065)** を、3 種類の OS で確認するラボです。
属性やコミュニティが「サブ AS の境界」と「コンフェデレーションの外側の境界」でどう変わるかを比べます。

> フォルダ名は既存の `BGP-Confideration` のままです（正しいつづりは Confederation）。

## トポロジー

```
                ┌────────────── AS65000 (confederation) ───────────────┐
                │    sub-AS 65001     │  sub-AS 65002   │ sub-AS 65003 │
 EXT-01 ────────┼─ R-01 ───── R-02 ───┼─ R-03 ─── R-04 ─┼──── R-05 ────┼──── EXT-02
 (AS65100)      │    └────────────────┼─────────────────┼──────┘       │   (AS65200)
                └──────────────────────────────────────────────────────┘
```

| ノード | OS | AS | Loopback | 生成する経路 |
|---|---|---|---|---|
| R-01 | Arista cEOS 4.34.1F | 65001 | 10.0.0.1 | 192.168.1.0/24 |
| R-02 | Arista cEOS 4.34.1F | 65001 | 10.0.0.2 | — |
| R-03 | FRR 10.5.1 | 65002 | 10.0.0.3 | 192.168.3.0/24 |
| R-04 | FRR 10.5.1 | 65002 | 10.0.0.4 | — |
| R-05 | Cisco XRd 25.4.1 | 65003 | 10.0.0.5 | 192.168.5.0/24 |
| EXT-01 | FRR 10.5.1 | 65100 | — | 198.51.100.0/24, 198.51.101.0/24, 198.51.102.0/24 |
| EXT-02 | FRR 10.5.1 | 65200 | — | 203.0.113.0/24 |

### セッション

| 種類 | 区間 |
|---|---|
| iBGP | R-01–R-02、R-03–R-04 |
| コンフェデレーション eBGP | R-02–R-03、R-04–R-05、R-01–R-05 |
| 外部 eBGP | R-01–EXT-01、R-05–EXT-02 |

- IGP は AS65000 全体で共通の OSPF area 0 です。
- AS65000 内のセッションはすべて Loopback 間で張ります。サブ AS 間にも `ebgp-multihop` が必要です。

## R-01 で付ける属性

| EXT-01 の経路 | 設定 | 届く範囲 |
|---|---|---|
| 198.51.100.0/24 | local-preference 250 | 全体。値もそのまま残る |
| 198.51.101.0/24 | `no-export` | AS65000 全体。外には出ない |
| 198.51.102.0/24 | `local-as`（NO_EXPORT_SUBCONFED） | サブ AS 65001 だけ |

## 使い方

```bash
sudo containerlab deploy -t bgp-confederation.clab.yml
ssh admin@R-01                  # cEOS: admin / admin
docker exec -it R-03 vtysh      # FRR
ssh clab@R-05                   # XRd: clab / clab@123
sudo containerlab destroy -t bgp-confederation.clab.yml --cleanup
```

XRd は BGP が確立してから最初の best path 計算まで約 2 分待つので、EXT-02 に経路が届くまで数分かかります。

## 検証結果

### 1. サブ AS をまたぐと AS_CONFED_SEQUENCE が付く

```
R-05# show bgp ipv4 unicast
*> 198.51.100.0/24    10.0.0.1     0    250      0 (65001) 65100 i
*> 198.51.101.0/24    10.0.0.1     0    100      0 (65001) 65100 i
```

- かっこ内がサブ AS の経路です。
- local-preference 250 は eBGP と違い、サブ AS を越えても残ります。
- `local-as` を付けた 198.51.102.0/24 はここに届いていません。

### 2. 外からは 1 つの AS に見える

```
EXT-02# show bgp ipv4 unicast
 *>  192.168.1.0/24   172.16.2.1        0 65000 i
 *>  198.51.100.0/24  172.16.2.1        0 65000 65100 i
```

- サブ AS 番号は取り除かれ、65000 だけが見えます。
- `no-export` を付けた 198.51.101.0/24 は届きません。

### 3. サブ AS の数は経路長に数えない

R-05 は 192.168.3.0/24 を 2 経路で受け取ります。

```
*> 192.168.3.0/24     10.0.0.1     0    100      0 (65001 65002) i
*                     10.0.0.3     0    100      0 (65002) i
```

かっこ内が長い方が選ばれています。RFC 5065 では AS_CONFED_SEQUENCE を AS_PATH の長さに含めないため、同点となり、別の条件で決まります。

## 確認コマンド

```bash
# cEOS
show ip bgp summary
show ip bgp 198.51.101.0/24

# FRR
docker exec R-03 vtysh -c 'show bgp ipv4 unicast'

# XRd
show bgp ipv4 unicast
show bgp ipv4 unicast neighbors 10.0.0.1
```

## 参考資料

- [RFC 5065: Autonomous System Confederations for BGP](https://www.rfc-editor.org/rfc/rfc5065.txt)
- [RFC 1997: BGP Communities Attribute](https://www.rfc-editor.org/rfc/rfc1997.txt)
- [FRRouting: BGP](https://docs.frrouting.org/en/latest/bgp.html)
