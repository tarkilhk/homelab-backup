# Recover the isolated Invoice Ninja pilot

This exercise uses one disposable primary. The reader extracts files into
a new private directory. It cannot write into a running application.
The operator supplies the trusted image index digest, repository ID,
full snapshot ID, manifest SHA-256, repository password file and exact
application key bytes corresponding to the selected capture. Save the
three non-secret identifiers separately from the catalog when recording
a verified point. Protect key material separately from the image kit.
The drill retains the identifiers in memory to simulate that record.

## Prepare and verify

From backend on the build machine, select a local Docker socket and the
three [billing images](../plans/024-v2/billing.md) by digest. Use new private
directories throughout. The kit contains only the reader, lab images,
importer and instructions. Keep the digest independently.

```sh
docker build --target reader -t hb-reader-lab:025 .
digest=$(.venv/bin/python scripts/offline_kit.py create "$d/kit" reader=hb-reader-lab:025 invoice="$invoice" mysql="$mysql" nginx="$nginx")
.venv/bin/python scripts/offline_kit.py verify "$d/kit" "$digest"
```

For the exercise use the disconnected daemon setup in
[the evidence log](../plans/024-v2/evidence.md#disconnected-kit). Start
with zero images and containers. Set DOCKER_HOST explicitly to its private
Unix socket before import. In an incident use a trusted copy of the importer
and independently held digest. Verify the reader ID returned by import.

```sh
export DOCKER_HOST="unix://$d/docker.sock"
.venv/bin/python scripts/offline_kit.py import "$d/kit" "$digest" > "$d/images.json"
export HB_READER_IMAGE=$(.venv/bin/python -c 'import json,sys; print(json.load(open(sys.argv[1]))["reader"])' "$d/images.json")
RUN_BILLING_DRILL=1 HB_RESTIC_BINARY=/tmp/hb-tools/usr/bin/restic .venv/bin/pytest -q -s tests/integration/test_billing_drill.py -x --tb=short
docker ps -aq
docker volume ls -q
docker network ls --filter type=custom -q
```

The test creates two revisions, advances the next cron fire time and removes
the test database and source before reading either point. It handles keys,
image mounts and isolated boots. The last three commands should print
nothing. Stop only the disposable daemon and remove only its lab directory.

## Extract one selected point without the console

For a detached lab repository use the imported reader ID. The four bind
sources are operator-controlled absolute paths. Use a new empty private
output parent. The example uses UID 0 inside a rootless, isolated daemon
so private host files remain accessible to their owner.

```sh
docker run --rm --pull never --network none --cap-drop ALL --read-only \
  --user 0:0 --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,noexec,size=128m \
  --mount "type=bind,src=$repository,dst=/primary,readonly" \
  --mount "type=bind,src=$password_file,dst=/password,readonly" \
  --mount "type=bind,src=$application_key_file,dst=/application,readonly" \
  --mount "type=bind,src=$output_parent,dst=/output" "$HB_READER_IMAGE" \
  --repository /primary --password-file /password --app-key /application \
  --repository-id "$repository_id" --snapshot-id "$snapshot_id" \
  --manifest-digest "$manifest_digest" --output /output/restored
```

The reader unpacks original documents under `restored/assets/private`
and logos under `restored/assets/public`. The SQL dump, two verified streams
and their inventory are under `restored/data`. Allow space for both the
streams and unpacked files. A clean extraction establishes readable bytes. Only
a separate isolated boot can establish an operational application. If a
key, digest or member is missing, stop and investigate. No automatic
selection of another generation, expiry or remote access is involved.
