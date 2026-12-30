# 描画で困ったとき

## SVG の文字切れ

- `viewBox="0 0 800 480"` のように正の幅・高さを指定する。固定幅は避け、背景が必要なら白い矩形を敷く。`role="img" aria-labelledby="title desc"` と対応する `<title id="title">`、`<desc id="desc">` を付ける。
- `<text>` は自動改行しない。全角は約1em、半角英数字は約0.6em。24pxの全角8字に左右16pxずつ余白を取るなら幅224px以上。太字は広めに取る。
- 枠を広げるか、意味の切れ目で `<tspan x="..." dy="1.3em">` を使う。縮小時の文字サイズは「フォントサイズ × 表示幅 ÷ viewBoxの幅」。小さすぎる場合はラベルを短くする。
- 日本語フォントは `"Noto Sans JP", "Hiragino Sans", "Yu Gothic", sans-serif` などを指定する。掲載先に同じフォントがなければ改めて確認する。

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

スキル同梱の `scripts/render-diagram.py` は Python 3、Chrome / Chromium、Mermaid の場合はさらに PATH 上の `mmdc` を使う。入力の隣の `<ファイル名>.preview/` に `full.png` と `small.png` を生成し、Mermaid では `diagram.svg` も保存する。再実行で同名の出力を置き換える。失敗時に残った前回の画像で判定しない。

- XML エラーは未エスケープの `&` や閉じタグを確認する。縦長なら掲載幅を下げるか問いごとに分割する。
- コマンドが使えなければ既存のブラウザや Mermaid プレビューで掲載幅と半幅を確認する。SVG なら導入済みの `rsvg-convert` も使える。

```bash
rsvg-convert -w 800 diagram.svg -o full.png
rsvg-convert -w 400 diagram.svg -o small.png
```
