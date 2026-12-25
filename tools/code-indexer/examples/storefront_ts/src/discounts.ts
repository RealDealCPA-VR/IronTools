import type { Cart } from './cart';
import { roundCents } from './pricing';

const COUPONS: Record<string, number> = { SPRING10: 10, VIP25: 25 };
const CODE_PATTERN = /^[A-Z]+\d{2}$/;

/** Apply the cart's coupon code as a percentage discount. */
export function applyCoupon(cart: Cart, amount: number): number {
  const code = cart.couponCode ?? '';
  if (!CODE_PATTERN.test(code)) {
    return amount;
  }
  const percent = COUPONS[code] ?? 0;
  return roundCents(amount * (1 - percent / 100));
}
