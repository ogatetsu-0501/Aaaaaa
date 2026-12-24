# 賃貸物件検索
Python + GitHub Actions。参考: https://zenn.dev/yamato_snow/articles/00e11d435247b3

## 実行
Actions の Housing search を手動実行できます。push ではテスト後、直前の正常終了runから途中保存を復元し、未取得の全物件を取得します。初回は全一覧ページを確認してから詳細取得を開始します。前回runが失敗している場合は原則自動再試行せず停止します。診断済みrunの明示的な復元指定のみ例外です。
手動実行も通常は件数上限なしです。必要に応じて max-requests に2以上を指定できます。checkpoint-run-id を空にすると新規開始します。結果・途中状態は housing-results Artifact に保存します。公開リポジトリでは成果物も第三者に見られ得るため写真・ログイン情報を含めません。
実行前に利用規約・許可範囲を確認してください。robots.txtを毎回確認し、最低10秒間隔（robots.txtでより長い間隔が指定される場合はその指定を優先）・単一接続・拒否/解析異常時停止。全件取得を保証しません。
ローカル: pip install -r requirements.txt; python -m unittest discover -s tests -v; python -m housing --limit 10
検索URLは config/urls.json、採点は config/scoring.json。local/checkpoint.json を保持して再実行すれば続きから。検索範囲変更時は退避してください。
手動レビューは local/reviews.json に掲載URLをキーとして保存。浴室/食洗機/家具配置は bath-penalty, dishwasher-penalty, layout-penalty に0〜2、washlet/washer-pan/two-personはtrue/false、commute-minutesは実測値。未確認はnull。防水パン（washer-pan）は参考情報で、必須条件・減点対象にはしません。洗濯機の設置寸法・給排水は個別に確認してください。
output/ に全件・星4以上のJSON/CSV/HTMLとreport.json。必須条件未確認は確認待ち。実際の通勤、駐車場空き、設備寸法は自動確定しません。
既存38件のCSV取り込み・道路地図連携・別掲載IDの同一住戸同定は今後の対応です。通勤検索は過去のrun IDを指定して手動再開できます。

## 通勤条件検索（開発中）
確定条件は config/commute.json。search-areas で検索する都県を指定でき、現在は千葉県×2駅（秋葉原・岩本町）の2通りです。CIでは目的駅ごとの全一覧を先に巡回し、重複排除後の総件数・取得済み件数・今回取得予定件数をログに表示します。詳細取得は5件ごとと最後に進捗を表示し、各物件の処理後に保存します。主要項目の欠落・賃料や管理費の不一致は品質確認待ちとして記録します。駅徒歩は20分以内です。robots.txtに従い、取得不可・条件未確認の場合は停止します。ローカルでは python -m housing.multi --destination 岩本町 で開始・再開できます。旧単一エリアのチェックポイントは自動移行します。物件詳細は掲載ID単位で共通化し、通勤時間・乗換回数は駅別に保存します。栃木・群馬は両駅の検索で利用者が対象外と確認したため除外します。現在のpushおよび手動実行の目的駅の既定値は秋葉原です。今回の千葉県限定検索は、最初の手動実行で checkpoint-run-id を空欄にして新規開始します。完了後、今回の実行IDを指定して別の目的駅を検索すると、取得済み物件の詳細を再利用できます。Actionsの手動実行では checkpoint-run-id に直前の実行IDを指定すると housing-results から local/commute-checkpoint.json を復元します。条件変更時はチェックポイントを退避してください。エアコンは指定しません。Actionsの実行時間上限は360分です。330分で巡回を中断して保存する時間を確保します。アクセス拒否・解析異常時は従来通り停止します。検索フォームのみの応答は地域別の確認待ちとして記録し、他地域の処理を進めます。未確認地域が残れば全件完了にはしません。

エラー一覧は output/page-errors.json と output/page-errors.csv および終了ログに保存します。個別掲載の301/302/303/307/308/404/410は取得保留として残りを継続します。転送先は公開URLのパスまで記録し、追跡しません。robots.txt・一覧の異常、403/429・通信障害などは停止してURLを記録します。保留は取得完了には含めません。

個別物件のHTTP 500/502/503/504は60秒以上（Retry-Afterやrobots.txtの指定が長ければその値を優先）待機して1回だけ再試行します。再失敗なら保留、2物件連続で再失敗した場合は全体停止します。再試行の結果と回数はエラー一覧に残し、403/429は即時停止します。

岩本町7件・秋葉原2件の利用者確認済み転送掲載IDは確認済み対象外として記録します。秋葉原の一覧にも含まれる場合は再取得せず、未確認の保留と区別します。結果には両駅の統合件数も出力します。

浴槽の色は手動レビュー local/reviews.json の掲載URLごとに silver-bathtub を true（銀色）、false（銀色ではない）、null（未確認）で記録します。true は評価の上限を星3とし、星4以上の候補から外します。未確認に追加減点は行いません。CSV/JSONに判定値と評価上限を出力します。

候補写真の確認は Candidate photo review ワークフローで実行します。候補ごとに浴室・間取り図・キッチン・洗濯機置き場の各1枚を検証し、重複URLは1回のみ取得します。公開CIでは画像本体を保存せず、出力JSON/CSVにURL、取得結果、空欄の手動判定列を保存します。画像からの評価は別工程です。個人PCでは `python -m tools.photo_probe --candidates output/candidates.json --report local/photo-review.json --count 0 --local-images local/photos` により利用条件の範囲内で保存できます。拒否や連続サーバー異常で停止します。

写真確認時にサンヴェルデ306号室（bc_100535311925）が利用者確認済み対象外になったため、保存済みの履歴は残し、統合候補の出力から除外します。浴室写真だけを個人PCで取得する場合は `python -m tools.download_bath_photos local/housing_photo_review.csv` を実行します。既に検証済みの画像URLを利用し、local/bath-photos.zip に保存します。画像取得拒否や連続異常時は停止し、公開CIへ写真をアップロードしません。
