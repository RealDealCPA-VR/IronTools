import { formatCurrency } from './format.js';

const BASE = '/api/v1';

/** Load one invoice from the billing API. */
export async function getInvoice(number) {
  const res = await fetch(`${BASE}/invoices/${encodeURIComponent(number)}`);
  if (!res.ok) {
    throw new Error(`failed to load invoice ${number}: ${res.status}`);
  }
  return res.json();
}

/** Create an invoice from a form payload. */
export async function createInvoice(payload) {
  const res = await fetch(`${BASE}/invoices`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  return res.json();
}

/** Render the totals box shown under the invoice table. */
export function renderTotals(invoice, currency) {
  const rows = [
    ['Subtotal', invoice.subtotal],
    ['Tax', invoice.tax],
    ['Total', invoice.total],
  ];
  return rows.map(([label, value]) => `${label}: ${formatCurrency(value, currency)}`).join('\n');
}
