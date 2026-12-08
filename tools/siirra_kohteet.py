#!/usr/bin/env python3
"""
Kohteiden siirto dev-bucketista tuotannon bucketiin (Cloudflare R2).

Kopioi kaiken kohteet/<kohde>/ -polun alta: metadata, huoneistojen data,
kuvat (myös piirtotyökalun alkuperäiset), kansikuvan ja raportin.
Dev-bucketista EI poisteta mitään, ja tuotannossa jo olevia kohteita EI
koskaan ylikirjoiteta.

Oletuksena skripti vain näyttää, mitä tekisi (kuivaharjoitus).

Käyttö:
    pip install boto3

    export R2_ENDPOINT=https://<account-id>.r2.cloudflarestorage.com
    export R2_ACCESS_KEY_ID=...
    export R2_SECRET_ACCESS_KEY=...
    export DEV_BUCKET=<dev-bucketin nimi>
    export PROD_BUCKET=<tuotantobucketin nimi>

    python3 siirra_kohteet.py                 # näyttää suunnitelman
    python3 siirra_kohteet.py --tee           # kopioi
    python3 siirra_kohteet.py --tee --vain as-oy-esimerkki-2026-12-01 ...
    python3 siirra_kohteet.py --tee --ohita testikohde-2026-11-27

Jos bucketit ovat eri Cloudflare-tileillä, anna tuotannolle omat tunnukset:
    PROD_R2_ENDPOINT, PROD_R2_ACCESS_KEY_ID, PROD_R2_SECRET_ACCESS_KEY

Samanniminen kohde molemmissa bucketeissa ohitetaan ja listataan. Valinnalla
--nimea-uudelleen se kopioidaan tuotantoon nimellä <kohde>-dev.
"""

import argparse
import os
import sys

PREFIX = "kohteet/"


def client(prefix=""):
    import boto3
    env = lambda k: os.getenv(prefix + k) or os.getenv(k)
    missing = [k for k in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY") if not env(k)]
    if missing:
        sys.exit(f"Puuttuvat ympäristömuuttujat: {', '.join(missing)}")
    return boto3.client("s3", endpoint_url=env("R2_ENDPOINT"),
                        aws_access_key_id=env("R2_ACCESS_KEY_ID"),
                        aws_secret_access_key=env("R2_SECRET_ACCESS_KEY"),
                        region_name="auto")


def list_keys(s3, bucket):
    keys, token = [], None
    while True:
        p = {"Bucket": bucket, "Prefix": PREFIX}
        if token:
            p["ContinuationToken"] = token
        r = s3.list_objects_v2(**p)
        keys += [(o["Key"], o.get("Size", 0)) for o in r.get("Contents", [])]
        if not r.get("IsTruncated"):
            return keys
        token = r.get("NextContinuationToken")


def group(keys):
    out = {}
    for k, size in keys:
        parts = k.split("/")
        if len(parts) >= 3 and parts[1].strip():
            out.setdefault(parts[1], []).append((k, size))
    return out


def plan(dev_groups, prod_ids, vain=None, ohita=(), nimea=False):
    kopioi, ristiriidat = [], []
    for kid in sorted(dev_groups):
        if vain and kid not in vain:
            continue
        if kid in ohita:
            continue
        if kid in prod_ids:
            if nimea and f"{kid}-dev" not in prod_ids:
                kopioi.append((kid, f"{kid}-dev"))
            else:
                ristiriidat.append(kid)
        else:
            kopioi.append((kid, kid))
    return kopioi, ristiriidat


def copy_object(src, src_bucket, dst, dst_bucket, src_key, dst_key):
    obj = src.get_object(Bucket=src_bucket, Key=src_key)
    dst.put_object(Bucket=dst_bucket, Key=dst_key, Body=obj["Body"].read(),
                   ContentType=obj.get("ContentType") or "application/octet-stream")


def run(src, dst, dev_bucket, prod_bucket, tee=False, vain=None, ohita=(), nimea=False, out=print):
    dev_groups = group(list_keys(src, dev_bucket))
    prod_ids = set(group(list_keys(dst, prod_bucket)))
    kopioi, ristiriidat = plan(dev_groups, prod_ids, vain, set(ohita), nimea)

    out(f"Dev-bucketissa {len(dev_groups)} kohdetta, tuotannossa {len(prod_ids)}.\n")
    if vain:
        for v in sorted(set(vain) - set(dev_groups)):
            out(f"  ! '{v}' ei löydy dev-bucketista")
    for kid, uusi in kopioi:
        files = dev_groups[kid]
        mb = sum(s for _, s in files) / 1e6
        nimi = kid if kid == uusi else f"{kid}  →  {uusi}"
        out(f"  {'KOPIOIDAAN' if tee else 'kopioitaisiin'}: {nimi}  ({len(files)} tiedostoa, {mb:.1f} Mt)")
    for kid in ristiriidat:
        out(f"  OHITETAAN (sama kohde on jo tuotannossa): {kid}")
    if not kopioi:
        out("\nEi kopioitavaa.")
        return kopioi, ristiriidat

    if not tee:
        out("\nKuivaharjoitus: mitään ei kopioitu. Aja uudelleen valinnalla --tee.")
        return kopioi, ristiriidat

    out("")
    for kid, uusi in kopioi:
        for key, _ in dev_groups[kid]:
            dst_key = PREFIX + uusi + key[len(PREFIX) + len(kid):]
            copy_object(src, dev_bucket, dst, prod_bucket, key, dst_key)
        out(f"  ✓ {uusi}")
    # tarkistus: jokainen tiedosto löytyy tuotannosta
    prod_now = {k for k, _ in list_keys(dst, prod_bucket)}
    puuttuu = [PREFIX + u + k[len(PREFIX) + len(kid):] for kid, u in kopioi for k, _ in dev_groups[kid]
               if PREFIX + u + k[len(PREFIX) + len(kid):] not in prod_now]
    out(f"\nValmis. {len(kopioi)} kohdetta kopioitu." if not puuttuu
        else f"\nVAROITUS: {len(puuttuu)} tiedostoa puuttuu tuotannosta, esim. {puuttuu[:3]}")
    return kopioi, ristiriidat


def main():
    ap = argparse.ArgumentParser(description="Kopioi kohteet dev-bucketista tuotantoon.")
    ap.add_argument("--tee", action="store_true", help="kopioi oikeasti (muuten vain näytetään suunnitelma)")
    ap.add_argument("--vain", nargs="+", help="kopioi vain nämä kohteet")
    ap.add_argument("--ohita", nargs="+", default=[], help="jätä nämä kohteet kopioimatta (esim. testikohteet)")
    ap.add_argument("--nimea-uudelleen", action="store_true",
                    help="kopioi tuotannosta jo löytyvä samanniminen kohde nimellä <kohde>-dev")
    a = ap.parse_args()

    dev_bucket, prod_bucket = os.getenv("DEV_BUCKET"), os.getenv("PROD_BUCKET")
    if not dev_bucket or not prod_bucket:
        sys.exit("Aseta DEV_BUCKET ja PROD_BUCKET.")
    if dev_bucket == prod_bucket:
        sys.exit("DEV_BUCKET ja PROD_BUCKET ovat samat.")
    run(client(), client("PROD_"), dev_bucket, prod_bucket, a.tee, a.vain, a.ohita, a.nimea_uudelleen)


if __name__ == "__main__":
    main()
