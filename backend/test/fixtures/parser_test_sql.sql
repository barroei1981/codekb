CREATE TABLE sales.orders (
  id INT PRIMARY KEY,
  customer_id INT REFERENCES customers(id),
  total NUMERIC(10, 2)
);

CREATE TABLE "Customers" (id INT, name TEXT);

CREATE VIEW order_view AS
SELECT o.id, format_money(o.total) FROM sales.orders o JOIN customers c ON c.id = o.customer_id;

CREATE MATERIALIZED VIEW totals AS SELECT sum(total) FROM sales.orders;

CREATE FUNCTION format_money(amount NUMERIC) RETURNS TEXT AS $$
  SELECT amount::text FROM currencies
$$ LANGUAGE sql;

CREATE PROCEDURE touch_orders(order_id INT) LANGUAGE sql AS $$
  UPDATE sales.orders SET total = 0 WHERE id = order_id;
  INSERT INTO audit_log (id) VALUES (order_id);
  DELETE FROM carts WHERE id = order_id;
$$;

CREATE TRIGGER orders_touched AFTER UPDATE ON sales.orders FOR EACH ROW EXECUTE FUNCTION log_change();

CREATE INDEX idx_orders ON sales.orders (customer_id);

CREATE TABLE currencies (code TEXT);
CREATE TABLE audit_log (id INT);
CREATE TABLE carts (id INT);
CREATE FUNCTION log_change() RETURNS TRIGGER AS $$ SELECT 1 $$ LANGUAGE sql;
INSERT INTO audit_log SELECT id FROM sales.orders;
