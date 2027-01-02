# EVPN/VXLAN の監視

[EVPNVXLAN](../EVPNVXLAN/) の Multi-Site 構成をもとに、ルーターを Arista cEOS に置き換え、アンダーレイとオーバーレイを監視する仕組みを加えたラボです。

![EVPN/VXLAN Multisite](../EVPNVXLAN/images/EVPNVXLAN.svg "EVPN/VXLAN Multisite figure")

AS 番号、アドレス、VNI、Route Target は元のラボと同じです。

- ルーター 17 台 (DCI 3、BGW 2、Spine 4、Leaf 8): cEOS 4.34.1F
- サーバー 8 台: Linux (FRR 10.5.1)
- 監視: gNMIc、collector、Prometheus、Loki、Grafana

## 使い方

```bash
containerlab deploy -t EVPNVXLAN-Monitoring.mon.clab.yml
```

監視なしで動かすときは `EVPNVXLAN-Monitoring.clab.yml` を使います。

メモリを約 30 GB 使います。起動から 4 分ほどで、すべての BGP と監視が揃います。それまではアラートが出ます。

Grafana と Prometheus は、ラボを動かすホストの `127.0.0.1` だけで待ち受けます。手元の PC から見るときは、ポートを転送します。

```bash
ssh -L 3000:localhost:3000 -L 9090:localhost:9090 <ユーザー>@<ホスト>
```

- Grafana: <http://localhost:3000> (ログイン不要、閲覧専用)
- Prometheus: <http://localhost:9090>

`EVPNVXLAN` とはノード名が同じなので、同時には起動できません。

## 画面

| 画面 | 見るもの |
|---|---|
| 1. 全体 | 異常の件数、トポロジ図の上の通信量 (アンダーレイとオーバーレイ)、アラート、ログ |
| 2. アンダーレイ | VTEP 間の損失率、BGP、BFD、ECMP、リンクごとの通信量とエラー |
| 3. オーバーレイ | サーバー間の損失率、VTEP の組・VNI ごとの通信量、EVPN、VTEP、MAC |
| 4. 機器の詳細 | 1 台ごとのポート、BGP、ログ。トポロジ図の機器をクリックすると開く |

「全体」のトポロジ図の見方:

- アンダーレイの線は、矢印の向きに流れる通信量です。黄色は損失なしで流せる目安 (片方向 4 Mbps) に近い状態、赤い点線は断です。
- 機器の枠は、緑が正常、黄色が破棄あり、赤がアラートありです。
- 線にカーソルを合わせると、両方向の通信量、破棄、グラフが出ます。
- 下のスライダーを動かすと、表示中の時間範囲の過去の状態に戻せます。
- オーバーレイの細い灰色の線は、疎通確認だけのトンネルです。100 kbps 以上になると色と値が付きます。

異常があるときは、次の順に見ます。

1. 「全体」のアラートで、対象と「確認すること」のコマンドを見る。
2. 「損失率の比較」で切り分ける。両方上がっていればアンダーレイ、サーバー間だけならオーバーレイに原因がある。
3. トポロジ図で赤い機器をクリックし、ログと BGP を見る。

## 仕組み

監視の部分は [monitoring-kit](../monitoring-kit/) が作ります。`monitoring/` と `EVPNVXLAN-Monitoring.mon.clab.yml` は生成物なので、直接編集しません。トポロジ、機器の設定、`monitoring.yml` を変えたら作り直します。

```bash
../monitoring-kit/generate.py . --reload   # 起動中のラボにも反映する
```

| 情報源 | 集めるもの |
|---|---|
| gNMI (gNMIc) | インターフェースのカウンタと状態、BGP のセッションと経路数 |
| eAPI (collector) | VTEP、MAC、BFD、EVPN 経路、ECMP、ログ |
| agent (Leaf とサーバー) | 疎通 (1 秒ごとの ICMP)、VTEP の組ごとの VXLAN 通信量 |

- cEOS には VTEP ごとの通信量カウンタがないので、Leaf の agent が上り回線の VXLAN パケットを数えます。
- cEOS は外からの接続を既定で遮断するので、agent は collector へ結果を送ります。
- 「あるはずのリンクと BGP」は、トポロジファイルと機器の設定から作ります。そのため、消えたセッションも検知できます。
- アラートの条件は `monitoring/prometheus/rules.yml` で確認できます。変えるときは `monitoring-kit/templates/rules.yml` を直します。画面に出すだけで、外部への通知はしません。

## 試してみる

### 通信を流す

```bash
./monitoring/traffic.sh SV-01 SV-08 5 120   # 5 Mbps を 120 秒
```

### リンク断 (サービスは続く)

```bash
docker exec RT-S-X-01 Cli -p15 -c $'configure\ninterface Ethernet1\nshutdown'
docker exec RT-S-X-01 Cli -p15 -c $'configure\ninterface Ethernet1\nno shutdown'
```

リンク、BGP、ECMP のアラートが出ますが、サーバー間の通信は続きます。

### BGP は正常なのに通信できない

Leaf 1 台だけ、VXLAN の UDP ポートを変えます。

```bash
docker exec RT-L-X-01 Cli -p15 -c $'configure\ninterface Vxlan1\nvxlan udp-port 4790'
docker exec RT-L-X-01 Cli -p15 -c $'configure\ninterface Vxlan1\nvxlan udp-port 4789'
```

BGP、VTEP、MAC はすべて正常のまま、SV-01 の通信だけが止まります。制御側だけの監視では見つからない障害です。

## 注意

- cEOS のアカウントは `admin` / `admin` です。検証用なので、外部のネットワークにつながないでください。
- cEOS はソフトウェアで転送するので、損失なしで流せるのは全サーバーの合計で 8 Mbps 程度です。
- BFD は 1 秒間隔、3 秒で断と判定します。既定の 0.9 秒では、リンクが正常でも負荷で誤検知し、BGP が切れることがありました。
- アンダーレイの図は Grafana のプラグイン [Network Weathermap NG](https://grafana.com/grafana/plugins/tamirsuliman-weathermap-panel/) 1.7.0 を使います。起動時にインターネットから取得するので、つながらない環境ではこの図だけ表示されません。
- RTT は仮想環境の値です。大きさよりも変化を見てください。
- CPU とメモリは、cEOS がホスト全体の値を返すので、機器ごとの指標としては表示していません。
- `config/rsyslog-no-pidfile.conf` は、ホストの AppArmor が原因で cEOS の rsyslog が再起動を繰り返すのを防ぐ設定です。
