-- Sample e-commerce database for QueryPilot.
-- Contains deliberate data quality problems (missing emails, duplicate customers,
-- inconsistent country spelling) so the profiling features have something to find.

SELECT setseed(0.42);

CREATE TABLE customers (
    customer_id SERIAL PRIMARY KEY,
    full_name   TEXT NOT NULL,
    email       TEXT,
    country     TEXT,
    segment     TEXT,
    signup_date DATE NOT NULL,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE products (
    product_id   SERIAL PRIMARY KEY,
    product_name TEXT NOT NULL,
    category     TEXT NOT NULL,
    price        NUMERIC(10,2) NOT NULL
);

CREATE TABLE orders (
    order_id     SERIAL PRIMARY KEY,
    customer_id  INTEGER NOT NULL REFERENCES customers(customer_id),
    order_date   DATE NOT NULL,
    status       TEXT NOT NULL,
    total_amount NUMERIC(12,2)
);

CREATE TABLE order_items (
    order_item_id SERIAL PRIMARY KEY,
    order_id      INTEGER NOT NULL REFERENCES orders(order_id),
    product_id    INTEGER NOT NULL REFERENCES products(product_id),
    quantity      INTEGER NOT NULL,
    unit_price    NUMERIC(10,2) NOT NULL
);

COMMENT ON TABLE customers IS 'People who have signed up to the shop.';
COMMENT ON COLUMN customers.is_active IS 'False once a customer has stopped buying (churned).';
COMMENT ON COLUMN orders.total_amount IS 'Order revenue: sum of quantity * unit_price of its items.';

-- Customers: 1000 over the last two years
INSERT INTO customers (full_name, email, country, segment, signup_date, is_active)
SELECT 'Customer ' || g,
       CASE WHEN random() < 0.05 THEN NULL ELSE 'customer' || g || '@example.com' END,
       (ARRAY['USA','India','Germany','UK','Canada','Australia'])[1 + floor(random()*6)::int],
       (ARRAY['Consumer','Corporate','Small Business'])[1 + floor(random()*3)::int],
       CURRENT_DATE - (random()*730)::int,
       random() > 0.15
FROM generate_series(1, 1000) g;

-- Inconsistent country spellings
UPDATE customers SET country = 'usa'    WHERE customer_id % 97 = 0;
UPDATE customers SET country = ' India' WHERE customer_id % 89 = 0;

-- Duplicate customers (same data, new ids)
INSERT INTO customers (full_name, email, country, segment, signup_date, is_active)
SELECT full_name, email, country, segment, signup_date, is_active
FROM customers WHERE customer_id <= 10;

-- Products
INSERT INTO products (product_name, category, price)
SELECT 'Product ' || g,
       (ARRAY['Electronics','Clothing','Home','Books','Sports'])[1 + (g % 5)],
       round((5 + random()*495)::numeric, 2)
FROM generate_series(1, 40) g;

-- Orders: active customers keep buying, churned customers stop part way through
INSERT INTO orders (customer_id, order_date, status)
SELECT c.customer_id,
       c.signup_date + (random() * (CURRENT_DATE - c.signup_date) *
                        CASE WHEN c.is_active THEN 1.0 ELSE 0.5 END)::int,
       (ARRAY['completed','completed','completed','completed','cancelled','refunded'])[1 + floor(random()*6)::int]
FROM customers c, generate_series(1, 12) g
WHERE c.customer_id <= 1000 AND random() < 0.6;

-- Order items: 1 to 3 products per order
INSERT INTO order_items (order_id, product_id, quantity, unit_price)
SELECT o.order_id, p.product_id, 1 + floor(random()*3)::int, p.price
FROM orders o
CROSS JOIN LATERAL (
    SELECT product_id, price FROM products
    ORDER BY random()
    LIMIT 1 + (o.order_id % 3)
) p;

UPDATE orders o
SET total_amount = t.total
FROM (SELECT order_id, SUM(quantity * unit_price) AS total FROM order_items GROUP BY order_id) t
WHERE o.order_id = t.order_id;

-- Read-only role the app can use for generated SQL
CREATE ROLE querypilot_ro LOGIN PASSWORD 'readonly';
GRANT CONNECT ON DATABASE shop TO querypilot_ro;
GRANT USAGE ON SCHEMA public TO querypilot_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO querypilot_ro;
