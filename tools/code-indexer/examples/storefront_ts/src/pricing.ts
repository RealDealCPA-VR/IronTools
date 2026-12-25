export const TAX_RATE = 0.08;

/** Round a money amount to whole cents. */
export const roundCents = (amount: number): number => Math.round(amount * 100) / 100;

/**
 * Calculate the total price of cart lines including sales tax.
 */
export function calculateCartTotal(lines: { quantity: number; unitPrice: number }[], taxRate: number = TAX_RATE): number {
  const subtotal = lines.reduce((sum, l) => sum + l.quantity * l.unitPrice, 0);
  return roundCents(subtotal * (1 + taxRate));
}

// legacy helper, not exported and never called
function unusedHelper(value: number): number {
  return value / 2;
}
