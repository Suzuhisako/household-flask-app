# AI家計簿 (AI Household Account Book)

Gemini AI のマルチモーダル画像解析を活用し、レシート画像から店舗名・日付・品目・カテゴリ・消費税を自動抽出して管理する Web アプリケーションです。**内税（税込）・外税（税抜）の両形式**に対応し、サマリーカード・支出一覧・AI解析詳細・カテゴリ別ドーナツチャートの全画面で統一された**税抜商品合計・消費税額**を表示します。

---

## 主な機能 (Features)

* **AI レシート自動解析 (Gemini Multimodal OCR)**
  * レシート画像から店舗名、購入日（`YYYY-MM-DD` 正規化）、品目ごとの金額・カテゴリ・税率（8% / 10%）、およびレシート記載の消費税額・合計金額を自動抽出します。
* **内税 (`inclusive`) / 外税 (`exclusive`) 両対応**
  * レシート登録時に「内税」「外税」を切り替えて解析・編集が可能です。
  * **外税レシート:** 品目金額をそのまま税抜小計として扱い、消費税を加算します。
  * **内税レシート:** レシート全体の消費税額を品目比率に応じて按分し、サマリーカード・AI詳細・ドーナツチャートのすべてで一貫した**税抜金額＋消費税**へ正規化して集計します。
* **月別フィルタ・リアルタイム検索・重複登録防止**
  * 年月ドロップダウンとキーワード検索（店舗名・商品名・カテゴリ）を組み合わせて即時絞り込みが可能です。
  * 同一の日付・店舗名・合計金額のレシート登録時には重複検知（HTTP `409 Conflict`）が働き、二重登録を防止します。
* **カテゴリ別支出ドーナツチャート (Chart.js)**
  * 選択中の月・検索条件に連動し、カテゴリ別の税抜支出割合と按分消費税額をインタラクティブに可視化します。

---

## システム構成 (Architecture)

* **Backend:** Python / Flask (`app.py`)
* **Frontend:** HTML / Tailwind CSS / Vanilla JavaScript / Chart.js (`templates/index.html`)
* **AI Model:** Google Gemini API (`google-genai`)
* **Database:** Google Cloud Firestore (`expenses` コレクション)
* **Hosting & Security:** Google Cloud Run (`asia-northeast1`) + Identity-Aware Proxy (IAP) による認証保護

---

## Firestore データ構造 (`expenses` コレクション)

| フィールド名 | 型 | 説明 |
| :--- | :--- | :--- |
| `store_name` | `string` | 店舗名 |
| `date` | `string` | 購入日 (`YYYY-MM-DD`) |
| `tax_mode` | `string` | 税区分 (`"inclusive"` または `"exclusive"`) |
| `subtotal_amount` | `number` | 商品小計 |
| `tax` | `number` | レシート記載の消費税額 |
| `total_amount` | `number` | 支払合計金額（税込） |
| `items` | `array` | 品目リスト (`name`, `amount`, `category`, `tax_rate`) |
| `created_at` | `timestamp` | 登録日時 (`SERVER_TIMESTAMP`) |

---

## ローカル実行・デプロイ手順

### 1. ローカル開発環境での起動

```bash
pip install -r requirements.txt
python app.py

```

##  ライセンス 

- **このプロジェクトはオープンソースであり、MITライセンスの下で公開されています。**
