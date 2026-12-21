In cart.py, adding the same item twice should add up the quantities, but it doesn't.
Fix that, and add `Cart.remove(sku, quantity=1)`: it lowers the item's quantity, drops
the item once it reaches zero or below, and raises KeyError for an item that isn't in
the cart.
