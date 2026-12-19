# Connector Roadmap

現時点の推奨運用は、各委員PCで `stdio` MCP として起動する方式です。

中央 HTTP MCP 化は、次の条件が満たされた後に行います。

- HTTPS endpoint
- OAuth 2.1
- 委員ごとの OAuth subject と Moodle token の対応
- Secret Manager による token 管理
- course / assignment allowlist
- 中央監査ログ
- rate limit
- request size limit
- 本番利用の委員会承認

中央化しても、単一の強い Moodle token を全員で共有しません。委員ごとの権限分離を維持します。
