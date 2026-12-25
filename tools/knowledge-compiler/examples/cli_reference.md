# invctl CLI Reference

`invctl` manages the inventory service from the command line.

## Synopsis

```text
usage: invctl [-h] [--config FILE] COMMAND ...
```

## invctl export

Export inventory items to a file.

```text
usage: invctl export [--format {csv,json}] [--limit N] [--dry-run] <output>
```

| Option | Type | Default | Description |
|---|---|---|---|
| `--format {csv,json}` | string | csv | Output format |
| `--limit N` | integer | 100 | Maximum number of rows to export |
| `--dry-run` | flag | | Show what would be exported without writing |
| `<output>` | path | | Destination file |

## invctl import

Import items from a CSV or JSON file.

```text
Usage: invctl import [OPTIONS] FILE
```

Options:

```text
  -f, --force            Overwrite items that already exist
  -b, --batch-size N     Items per batch (default: 50)
  --source-region REGION Region the file was exported from
```

## invctl purge

Deletes every item in a category.

```text
usage: invctl purge --category NAME [--yes]
```

- `--category NAME`: category to purge, one of `tools`, `parts`, `misc`
- `--yes`: skip the confirmation prompt
