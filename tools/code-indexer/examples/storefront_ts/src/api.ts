import { Cart } from './cart';
import { formatPrice } from './format';

const BASE_URL = 'https://inventory.example.com/api/v1';

/** Fetch the inventory list from the inventory service HTTP API. */
export async function fetchInventory(category?: string): Promise<unknown[]> {
  const url = `${BASE_URL}/items${category ? `?category=${encodeURIComponent(category)}` : ''}`;
  const res = await fetch(url, { headers: { Accept: 'application/json' } });
  if (!res.ok) {
    throw new Error(`inventory request failed: ${res.status}`);
  }
  return (await res.json()).items;
}

/** Build a cart from a list of SKUs and print its total. */
export async function quickCheckout(skus: string[]): Promise<string> {
  const cart = new Cart();
  for (const sku of skus) {
    cart.addItem(sku, 9.99);
  }
  const ratio = cart.total() / 2; // division, not a regex
  return formatPrice(ratio * 2);
}
