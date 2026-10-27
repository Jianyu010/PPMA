- 2026-10-27 — **An app's own confirmation is in the Feed too (#1650)**: every App SDK app serves
  its pending confirmations on its pairing port (`GET /_ppma/confirmations`, `POST
  /_ppma/confirmations/{id}`), the bridge relays them (`GET /confirmations`), and the Feed lists
  each as a `confirmation` item naming its app, answered with `POST /_local/feed/{id}/confirm`
  (`allow`, `dont_allow`, `dismiss`). The app still records the outcome (`path: asked`); an answer
  is tied to a digest of the words the owner saw (409 when they changed), and a question window
  for a confirmation settled elsewhere closes itself. ADR-0038 Amendment 4.
