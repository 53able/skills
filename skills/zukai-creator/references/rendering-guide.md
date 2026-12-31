# 描画で困ったとき

## SVG の文字切れ

- `viewBox="0 0 800 480"` のように正の幅・高さを指定する。固定幅は避け、背景が必要なら白い矩形を敷く。`role="img" aria-labelledby="title desc"` と対応する `<title id="title">`、`<desc id="desc">` を付ける。
- `<text>` は自動改行しない。全角は約1em、半角英数字は約0.6em。24pxの全角8字に左右16pxずつ余白を取るなら幅224px以上。太字は広めに取る。
- 枠を広げるか、意味の切れ目で `<tspan x="..." dy="1.3em">` を使う。縮小時の文字サイズは「フォントサイズ × 表示幅 ÷ viewBoxの幅」。小さすぎる場合はラベルを短くする。
- 日本語フォントは `"Noto Sans JP", "Hiragino Sans", "Yu Gothic", sans-serif` などを指定する。掲載先に同じフォントがなければ改めて確認する。

## 時間軸の帯・入れ子の座標

- 要素を書く前に、時点ごとの x と主体ごとの y（列で分けるなら逆）を決め、全要素をその値から置く。同じ時点は同じ x にする。
- 帯の `width` は「終了の x − 開始の x」。ラベルが入らなければ帯を伸ばさず、外に置いて対応させる。
- 入れ子は内側の寸法を先に決め、外枠を「内側の全体＋一定の余白＋見出し」にする。同じ階層は幅・高さ・余白を揃える。

## Mermaid の配置・構文

ノードIDは `n1` のような英数字（`call`、`end` などの予約語は構文エラーになる）、記号入りのラベルは引用符で囲む。長いラベルは `<br/>` で区切り、短い条件は辺に、補足を伴う条件は箱に置く。flowchart の `wrappingWidth` を広げないと、`<br/>` で区切った行も途中で折り返される。線のラベルの背景を白にするときは文字色も `linkStyle` で指定する。背景だけだと、暗いテーマで文字が読めなくなる。

```mermaid
%%{init: {"themeVariables": {"edgeLabelBackground": "#ffffff"}, "flowchart": {"wrappingWidth": 600, "nodeSpacing": 24, "padding": 10}}}%%
flowchart TD
  accTitle: データの取得先
  accDescr: キャッシュにあればその値を返し、なければ保存元から取得する。
  A{"キャッシュにある？"} -->|ある| B["値を返す"]
  A -->|ない| C["保存元から取得"]
  linkStyle default color:#333333
```

## 描画に失敗したら

スキル同梱の `scripts/render-diagram.py` は Python 3、Chrome / Chromium、Mermaid の場合はさらに PATH 上の `mmdc` を使う。入力の隣の `<ファイル名>.preview/` に `full.png`（掲載幅）、`small.png`（半幅）、`notext.png`（半幅で文字を隠した画像）を生成し、Mermaid では `diagram.svg` も保存する。再実行で同名の出力を置き換える。失敗時に残った前回の画像で判定しない。

- XML エラーは未エスケープの `&` や閉じタグを確認する。縦長なら掲載幅を下げるか問いごとに分割する。
- コマンドが使えなければ既存のブラウザや Mermaid プレビューで掲載幅と半幅を確認する。SVG なら導入済みの `rsvg-convert` も使える。この方法では `notext.png` が出ないので、作れなければ文字を隠した確認は未確認とする。

```bash
rsvg-convert -w 800 diagram.svg -o full.png
rsvg-convert -w 400 diagram.svg -o small.png
```
