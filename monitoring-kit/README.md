# monitoring-kit

containerlab のラボに、監視一式 (収集、アラート、Grafana の画面) を付けるキットです。トポロジファイルと機器の設定を読み、ラボに合わせた設定と画面を作ります。

元のトポロジファイルと機器の設定は変更しません。

## 使い方

1. ラボのフォルダに、設定ファイル `monitoring.yml` を置く。
2. 生成する。

   ```bash
   ./monitoring-kit/generate.py EVPNVXLAN-Monitoring
   ```

3. 生成されたトポロジで起動する。

   ```bash
   containerlab deploy -t EVPNVXLAN-Monitoring/EVPNVXLAN-Monitoring.mon.clab.yml
   ```

4. <http://localhost:3000> を開く。

監視なしで動かすときは、元の `*.clab.yml` で起動します。

| オプション | 動作 |
|---|---|
| なし | 生成する。変わったファイルだけを書く |
| `--reload` | 生成して、起動中のラボの監視に反映する。Grafana などは再起動するが、機器の通信は止まらない |
| `--check` | 生成済みのファイルが最新か確かめる。古ければ終了コードが 1 になる |

機器や監視用のコンテナを増減したときは、`--reload` では反映されません。ラボを起動し直してください。

必要なもの: Python 3 (3.12 で確認) と PyYAML。

## 設定ファイル

必須なのは `roles` だけです。

```yaml
# 役割: 機器名のパターン。図の上の段から順に書く
roles:
  spine: RT-S-*
  leaf: RT-L-*
  host: SV-*          # サーバー。サーバー間の疎通を測る
  ignore: TEST-*      # 監視しない機器
```

| 項目 | 内容 | 省略時 |
|---|---|---|
| `parts` | 使う部品。`underlay`、`overlay`、`service` から選ぶ | 3 つすべて |
| `sites` | 拠点: 機器名のパターン。2 拠点なら、オーバーレイの図を左右に分ける | 1 拠点 |
| `link_mbps` | 損失なしで流せる目安 (片方向 Mbps)。図の色の基準 | 4 |
| `ports` | ホスト側のポート。`{grafana: 3000, prometheus: 9090}` | 3000 と 9090 |
| `nodes` | 設定から読めないアドレスの指定。`{SV-01: {ip: 192.168.10.1/24}}` | 自動 |
| `map` | アンダーレイの図での位置。`{underlay: {RT-S-01: [240, 200]}}` (960 x 664) | clab の図の配置 |
| `topology` | 元のトポロジファイル名。`*.clab.yml` が複数あるときに使う | 自動 |

`dci` は拠点間の回線の役割として、`spine` は「Spine ごとの受信量」の対象として扱います。`host` と `ignore` にも決まった意味があります。ほかの役割名は自由です。

## 部品

| 部品 | 画面とアラート |
|---|---|
| `underlay` | リンク、Port-Channel、BGP、BFD、機器間の損失率、ECMP (ECMP はオーバーレイがあるときだけ) |
| `overlay` | VTEP の組と VNI ごとの通信量、EVPN、リモート VTEP、MAC |
| `service` | サーバー間の損失率と RTT。試験用の `monitoring/traffic.sh` |

「全体」と「機器の詳細」の画面は、どの組み合わせでも作ります。

## 設定から自動で読むもの

- リンク: トポロジファイル
- あるはずの BGP: 機器の `router bgp`。peer group、BGP Unnumbered、Port-Channel、待ち受け (`bgp listen range`) に対応
- VTEP と VNI: `interface Vxlan1` と、Linux の `ip link add ... type vxlan`。複数台で 1 つのアドレスを共有していれば、1 つの VTEP として扱う
- Port-Channel: `channel-group` と、Linux の `ip link set ... master bond0`。下の「Port-Channel の扱い」を参照
- 正常時の数 (リモート VTEP、MAC、経路): 上の情報から計算する

管理 API が設定にない cEOS では、起動後に eAPI と gNMI、検証用のアカウント `admin` / `admin` を有効にします。

## Port-Channel の扱い

メンバーのつながる先から、正常な状態を決めます。

| 構成 | 正常な状態 |
|---|---|
| 全メンバーが同じ機器につながる | 全メンバーが使用中 |
| 複数の機器につながるが、相手が同じ LACP system-id か MLAG を使う (EVPN マルチホーミングなど) | 全メンバーが使用中 |
| 別々の機器にまたがる | 1 台の側だけが使用中で、残りは待機 |

- メンバーの状態は「使用中」「待機」「断」の 3 つです。待機は、リンクは正常で、別の機器につながる側が使われている状態です。
- 待機側の機器との BGP も「待機」とし、断には数えません。使用中の側も切れると、断になります。
- 2 本以上を束ねた Port-Channel は、アンダーレイの図のリンクの付け根に、メンバーごとの小さな枠を出します。緑は使用中、青は待機、赤は断です。

| アラート | 条件 |
|---|---|
| Port-Channel がダウン | 使用中も待機もない |
| Port-Channel のメンバーが足りない | 使用中の数が正常時より少ない |
| Port-Channel の予備がない | 使用中はあるが、待機がない。通信は続くが、次に切れると止まる |

## 対応する機器

| 機器 | 集め方 |
|---|---|
| Arista cEOS | gNMI、eAPI、機器内の agent。ログも集める |
| FRR (Linux) | 機器内の agent。Python 3 が必要。ログは集めない |
| サーバー (Linux) | 機器内の agent。Python 3 が必要 |

Cisco XRd、Juniper、Nokia SR Linux には対応していません。含まれていると、機器名を示して止まります。

機種を足すときは、次の 2 か所を変えます。画面とアラートは共通の名前の値を見るので、変更は要りません。

1. `lab.py`: 設定を読む関数と `PLATFORMS`
2. `runtime/`: 値の集め方。`gnmi_oper_status`、`gnmi_in_octets`、`gnmi_session_state` など、既存と同じ名前で出す

## ファイル

| ファイル | 役割 |
|---|---|
| `generate.py` | 生成コマンド。トポロジ、gNMIc、Prometheus の設定を作る |
| `lab.py` | トポロジと機器の設定を読む |
| `maps.py` | トポロジ図 2 枚を作る |
| `dashboards.py` | 画面のひな形に、ラボごとの内容を入れる |
| `templates/` | 画面、アラート、各ソフトの設定のひな形 |
| `runtime/` | ラボの中で動くプログラム |

ラボ側の `monitoring/` と `*.mon.clab.yml` は生成物です。直接直すと、次の生成で上書きされます。

## 注意

- アンダーレイの図は Grafana のプラグイン [Network Weathermap NG](https://grafana.com/grafana/plugins/tamirsuliman-weathermap-panel/) 1.7.0 を使います。起動時にインターネットから取得するので、つながらない環境ではこの図だけ表示されません。
- cEOS 側でポートを `shutdown` しても、対向の FRR のポートは up のままです。FRR との間のリンク断は、cEOS 側の 1 件だけになります。
- アラートは画面に出すだけで、外部への通知はしません。
