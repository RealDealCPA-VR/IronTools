import { calculateCartTotal, TAX_RATE } from './pricing';
import { applyCoupon } from './discounts';

/** A line in the shopping cart. */
export interface CartLine {
  sku: string;
  quantity: number;
  unitPrice: number;
}

/**
 * Shopping cart (basket) holding products before checkout.
 */
export class Cart {
  private lines: CartLine[] = [];
  couponCode?: string;

  /** Add a product to the cart, merging quantities for the same SKU. */
  addItem(sku: string, unitPrice: number, quantity = 1): void {
    const existing = this.lines.find((l) => l.sku === sku);
    if (existing) {
      existing.quantity += quantity;
    } else {
      this.lines.push({ sku, quantity, unitPrice });
    }
  }

  /** Remove a product from the cart. */
  removeItem(sku: string): boolean {
    const before = this.lines.length;
    this.lines = this.lines.filter((l) => l.sku !== sku);
    return this.lines.length < before;
  }

  items(): CartLine[] {
    return [...this.lines];
  }

  /** Total price of the cart including tax and any coupon discount. */
  total(): number {
    const gross = calculateCartTotal(this.lines, TAX_RATE);
    return this.couponCode ? applyCoupon(this, gross) : gross;
  }
}
