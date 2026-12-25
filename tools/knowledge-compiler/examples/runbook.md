# Inventory Service Runbook

Operational procedures for the inventory service. Every command here uses `python -c`
so the runbook can be executed on Linux, macOS and Windows alike.

## Prerequisites

- `python` 3.10 or later must be installed and on your PATH.
- Read access to the inventory configuration repository.

## Health check the service

Verifies that the service configuration is sane before a deploy.

| Parameter | Description | Default |
|---|---|---|
| `<SERVICE_NAME>` | Name of the service to check | |
| `<PORT>` | TCP port the service listens on | 8080 |

1. Print the interpreter major version:

   ```bash
   python -c "import sys; print('python', sys.version_info[0])"
   ```

   You should see `python 3`.

2. Build the health URL for the service:

   ```bash
   python -c "print('http://localhost:<PORT>/health/<SERVICE_NAME>')"
   ```

   Expected output:

   ```text
   http://localhost:<PORT>/health/<SERVICE_NAME>
   ```

3. Confirm the port is in the valid range. The command should exit with code 0.

   ```bash
   python -c "import sys; p = int('<PORT>'); sys.exit(0 if 0 < p < 65536 else 1)"
   ```

## Rotate the API key

Generates a new API key for a service and stores it in the service configuration file.

> **Warning:** Rotating the key immediately invalidates the old key. Clients that still use
> the old key will fail until they are updated.

- `{{service_name}}`: name of the service whose key is rotated.
- `{{region}}`: deployment region, one of `us-east`, `eu-west`, `ap-south`.

1. Create a file `config/service.ini` with the following content:

   ```ini
   [service]
   name = {{service_name}}
   region = {{region}}
   ```

2. Generate a new key and save the output as `NEW_KEY`:

   ```bash
   python -c "import hashlib; print(hashlib.sha256(b'{{service_name}}-{{region}}').hexdigest()[:16])"
   ```

3. Append the key to the configuration file. It should print `key stored`.

   ```bash
   python -c "open('config/service.ini', 'a').write('key = $NEW_KEY\n'); print('key stored')"
   ```

4. Verify that exactly one key is present:

   ```console
   $ python -c "print(open('config/service.ini').read().count('key ='))"
   1
   ```

## Bootstrap a workspace

Creates a scratch workspace with a settings file owned by `<OWNER>`.

### Step 1: Create the workspace directory

```bash
mkdir -p workspace/data
cd workspace
```

### Step 2: Write the settings

Save the following as `settings.json`:

```json
{"owner": "<OWNER>", "retention_days": 7}
```

### Step 3: Validate the settings

```python
import json

with open("settings.json") as fh:
    cfg = json.load(fh)
assert cfg["retention_days"] > 0
print("owner:", cfg["owner"])
```

You should see `owner: <OWNER>`.

## Purge old log files

> **Danger:** This permanently deletes every rotated log file. It cannot be undone.

1. Remove the rotated logs (paths are relative to the service data directory):

   ```bash
   rm -rf logs/archive
   ```

2. Confirm the directory is gone. You should see `purged`.

   ```bash
   python -c "import os; print('purged' if not os.path.exists('logs/archive') else 'still there')"
   ```

## Back up the database

Requires `pg_dump` 14 or later on the PATH.

1. Announce the maintenance window in the team channel.
2. Dump the database and compress it:

   ```bash
   pg_dump -h <DB_HOST> -p <DB_PORT> inventory | gzip > backup.sql.gz
   ```

3. Record the size of the backup:

   ```bash
   python -c "import os; print(os.path.getsize('backup.sql.gz'))"
   ```
