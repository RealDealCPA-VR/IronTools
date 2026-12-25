// Display helpers for the billing web UI.

const SYMBOLS = { USD: '$', GBP: '£' };

/**
 * Format a number as a currency string for display, e.g. "$1,234.50".
 */
export function formatCurrency(amount, currency = 'USD') {
  const symbol = SYMBOLS[currency];
  if (!symbol) {
    throw new Error(`unsupported currency ${currency}`);
  }
  return `${symbol}${amount.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function formatDate(iso) {
  const d = new Date(iso);
  return d.toISOString().slice(0, 10);
}
