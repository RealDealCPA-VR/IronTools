# Inventory API Reference

Base URL: `http://localhost:8080/api/v1`

All requests must send an `Authorization: Bearer <TOKEN>` header.

## Endpoint summary

| Method | Path | Description |
|---|---|---|
| GET | /health | Service health |

## List items

`GET /items`

Returns a page of inventory items, newest first.

### Query parameters

| Name | Type | Required | Description |
|---|---|---|---|
| `limit` | integer | no | Maximum number of items to return (default: 20) |
| `category` | string | no | Filter by category, one of `tools`, `parts`, `misc` |
| `in_stock` | boolean | no | Only return items with stock on hand |

Example response:

```json
{"items": [{"id": "it-1", "name": "Wrench", "category": "tools"}], "next": null}
```

## Get an item

### `GET /items/{item_id}`

Fetch a single item by its identifier.

| Parameter | In | Type | Description |
|---|---|---|---|
| `item_id` | path | string | The item identifier, e.g. `it-1` |

## Create an item

`POST /items`

Creates a new inventory item and returns it with its assigned id.

Request body:

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | yes | Display name |
| `category` | string | yes | One of `tools`, `parts`, `misc` |
| `quantity` | integer | no | Initial stock (default: 0) |
| `unit_price` | number | no | Price per unit in USD |

## Delete an item

`DELETE /items/{item_id}`

Permanently removes the item. Returns `204 No Content`.
