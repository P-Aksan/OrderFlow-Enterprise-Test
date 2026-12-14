# OrderFlow Enterprise architecture

```text
React + TypeScript (5173) -> FastAPI (8000) -> MySQL (durable order record)
                                           -> Kafka topic: orders (3 partitions)
Kafka -> reporting consumer -> JSONL + Excel workbook
Airflow -> scheduled daily aggregate -> reports
Optional integrations -> Google Sheets API / SMTP email
```

The API writes an order to MySQL before publishing the event. This protects the order record if Kafka is temporarily unavailable. A production deployment should add a transactional outbox and a dead-letter topic to guarantee delivery across database and broker failures. The reporting consumer commits offsets after exports; it checks the workbook for an existing order ID to reduce duplicate rows.

## Canonical event schema
`event_version`, `event_type`, `order_id`, `customer_name`, `customer_email`, `product_sku`, `product_name`, `quantity`, `unit_price`, `amount`, `status`, `order_time`. All producers and consumers must use this schema.
