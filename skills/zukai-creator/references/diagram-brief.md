# ブリーフ: 根拠と図の部品の対応を残す

ブリーフは、図の要素・関係・根拠を JSON にまとめたもの。入力が長い図、主張が多い図、対応表を求められた図で使う。要素が数個の図では作らなくてよい。

## 作り方

スキル同梱の `assets/diagram-brief-template.json` を複製して埋める。必須なのは `purpose`、`audience`、`message`、`elements`、`relationships`、`selected_pattern`。グループがない図では、`groups` を `[]` にする。

- `purpose` / `audience` / `message`: 図の目的、読者、主メッセージ。
- `elements`: 意味を担う要素。`id` と `label` を付ける。図のノードIDやSVGのグループIDをこの `id` に合わせると、後から照合しやすい。
- `relationships`: 要素間の関係。`from` / `to` / `verb`（関係の意味）/ `direction` / `kind`。
- `groups`: 枠や層など、要素のまとまり。
- `selected_pattern`: 選んだ型。比べた候補は `candidate_patterns` に残す。
- `open_questions`: 入力から確定できなかった関係。ここに書いたものを確定した関係として描かない。
- `explanation`: 説明設計。下はこの項目だけの例で、単独ではブリーフとして成立しない。

```json
{
  "explanation": {
    "reader_question": "キャッシュがある場合とない場合で取得経路はどう変わるか？",
    "understanding_gap": "キャッシュミス時にどこから取得するかが分からない",
    "visual_strategy": "答えの核は取得元の違い。ヒットとミスを同じ配置の二段に並べ、経路の到達点の位置（キャッシュで止まる／保存元まで届く）で表す。長さは所要時間を示さない模式図",
    "output_format": "svg",
    "source_basis": [
      {"id": "s1", "text": "入力の記述: ヒットならキャッシュ、ミスなら保存元から取得する"}
    ],
    "claim_visual_map": [
      {"claim": "ヒット時はキャッシュから取得する", "source_ids": ["s1"], "element_ids": ["e1", "e2"]},
      {"claim": "ミス時は保存元から取得する", "source_ids": ["s1"], "element_ids": ["e1", "e3"]}
    ]
  }
}
```

- `reader_question`: 図を見た後に読者が答えられる一つの問い。
- `understanding_gap`: 現在の理解で欠けている関係・区別・変化。
- `visual_strategy`: 答えの核（違い・変化・関係）を一つ挙げ、位置・形・長さ・重なり・余白のどれで表すかを書く。経路そのものが答えならそう書く。「分かりやすく並べる」「箱と矢印で示す」だけでは構図が決まっていない。
- `output_format`: `mermaid` または `svg`。納品ファイルと一致させる。
- `source_basis`: 根拠の `id` と `text`。入力の段落や、外部ソースのURLと該当箇所を追えるように書く。
- `claim_visual_map`: 主要な主張を、根拠の `source_ids` と要素の `element_ids` に対応づける。

`explanation` を持たない旧形式のブリーフも検証できる。

## 検証

スキルディレクトリから実行する。

```bash
python3 scripts/check-diagram-brief.py path/to/brief.json
```

検証するのは、必須項目、型、IDの重複、関係・グループ・対応表が参照するIDの存在。関係の `from` や `to` が空でも検出しない。エラーは直す。警告（ラベルの重複、方向があるのに `verb` が空）は入力と照らして、直すか、残す理由を記録する。

検証が通っても、主張が入力に沿っていることや、図が読めることは分からない。意味の照合と描画の確認は別に行う。
