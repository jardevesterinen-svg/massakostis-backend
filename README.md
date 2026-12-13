# Massakostis-backend (v8)

FastAPI + Cloudflare R2 + ReportLab. Ympäristömuuttujat: `R2_BUCKET_NAME`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT`, `PUBLIC_URL`.

- `main` = tuotanto, `dev` = kehitys (Railwayn development-ympäristö kannattaa kytkeä seuraamaan `dev`-haaraa).
- Endpointit ja R2-polut ovat samat kuin v7:ssä. Raportin ulkoasu on sama; v8 lisää sivunvaihdot huoneistosivuille,
  kuvien korkeusrajan, "Muu"-materiaalin tulostuksen ja alatunnisteet kaikille sivuille.
