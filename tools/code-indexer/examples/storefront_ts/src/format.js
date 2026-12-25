const { roundCents } = require('./pricing');

/**
 * Format a price for display, e.g. "$12.50".
 */
function formatPrice(amount, currency = 'USD') {
  const symbol = currency === 'USD' ? '$' : `${currency} `;
  return `${symbol}${roundCents(amount).toFixed(2)}`;
}

module.exports = { formatPrice };
