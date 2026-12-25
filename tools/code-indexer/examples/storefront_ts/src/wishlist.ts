import { Cart } from './cart';

/** A saved-for-later list that can be moved into a cart. */
export class WishList extends Cart {
  moveToCart(target: Cart): number {
    let moved = 0;
    for (const line of this.items()) {
      target.addItem(line.sku, line.unitPrice, line.quantity);
      moved += 1;
    }
    return moved;
  }
}
