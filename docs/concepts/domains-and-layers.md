---
title: Domains and layers
description: How source systems hold your sources, how a domain owns its gold, why bronze and silver are fixed, and how you name your own model layers.
---

Every table in a Nimblestax project belongs to one source system or one domain, and to one layer. Together with the table's own name, they make its logical name: its real name without the environment, such as `silver.square.orders` under the `layer-catalogs` [naming style](naming.md). Your SQL reads tables by logical name, and Nimblestax resolves each one to a real catalog and schema in every environment.

## Source systems and domains

A source system is where data comes from, such as Square or Salesforce. It holds sources, in a folder under `systems/`. A domain is a unit of ownership and access that builds gold, such as `sales` or `finance`. It holds gold models and seeds, in a folder under `domains/`. `nimblestax.platform.yaml` lists both:

```yaml
systems:
  - square
  - shopify
domains:
  - shared
  - sales
  - finance
```

Raw data is organised by where it comes from, and gold by who uses it:

```text
systems/
  square/sources/orders.yaml            # bronze.square.orders, silver.square.orders
domains/
  sales/models/gold/fct_orders.yaml     # gold.sales.fct_orders
  finance/models/gold/fct_revenue.yaml  # gold.finance.fct_revenue
```

A source system has the two source layers, `bronze` and `silver`, and nothing else. A domain has the model layers, and no `bronze` or `silver`. So no schema is created that would sit empty: under `layer-catalogs`, square's tables are in `prod_bronze.square` and `prod_silver.square`, and sales' in `prod_gold.sales`.

Each source system gets one ingest pipeline, which lands its sources in bronze and writes their silver. Each domain gets one gold pipeline, which builds its gold models and seeds.

A source belongs in its source system's folder. A source in a domain's `sources/` folder fails with [`NSX135`](../reference/rules/nsx135.md).

## Who reads what

Tables are built in one direction:

1. Bronze: each source system lands its own raw data.
2. Silver: reads only its own source system's bronze.
3. The shared domain's gold: reads any source system's silver.
4. Every other domain's gold: reads any source system's silver, the shared domain's gold and its own gold.

So one source system can feed several domains, and lands its data once. No domain reads another domain's gold, except the shared domain's. See [`NSX209`](../reference/rules/nsx209.md).

## Source layers: bronze and silver

Every source makes two tables, in two layers that are always called `bronze` and `silver`:

- Bronze keeps rows as they landed. Only its own silver reads it.
- Silver is typed, deduplicated by key, and checked against [expectations](expectations.md). Gold models read silver.

Nimblestax decides what each of these layers does, so you can't rename them, add a third or remove one. If you need another step after silver, add a model layer. `nimblestax.platform.yaml` has no field for them.

## Model layers

Gold models and seeds fill model layers, and you name them. A new project has one, `gold`:

```yaml
naming:
  style: layer-catalogs
  layers:
    models: [gold]
```

Add more to shape gold for the people who use it, such as `marts` or `serving`:

```yaml
  layers:
    models: [gold, marts]
```

Each model layer holds every domain's tables, so under `layer-catalogs`, `marts.sales.fct_orders` is a table in each environment's marts catalog, such as `prod_marts`, beside `gold.sales.fct_orders` in `prod_gold`. A model layer adds catalogs or schemas, not a pipeline: each domain still has one gold pipeline, and it builds each table after the tables it reads.

A seed lands in its domain's first model layer by name, such as `gold.sales.regions`.

Model layers have no order. A gold model can read any model layer in its own domain, in either direction, so a model in `marts` can read `gold`, and a model in `gold` can read `marts`. The order you list them in changes nothing. What Nimblestax refuses is a loop, where gold models read each other and none can be built first, even when the loop crosses layers. See [`NSX208`](../reference/rules/nsx208.md).

A model layer can't be called `bronze` or `silver`. See [`NSX126`](../reference/rules/nsx126.md). A domain can't share a layer's name, so no domain is called `bronze`, `silver` or a model layer's name. See [`NSX134`](../reference/rules/nsx134.md).

## A gold model's folder sets its layer

A gold model's layer is the first folder under its domain's `models/` folder. There is no `layer` field:

```text
domains/sales/models/gold/fct_orders.yaml    # gold.sales.fct_orders
domains/sales/models/marts/fct_orders.yaml   # marts.sales.fct_orders
```

So a gold model's path names its domain, its layer and its table. The two files above are two tables, because they are in two layers.

A file directly in `models/`, or in a first folder that isn't a model layer, fails with [`NSX127`](../reference/rules/nsx127.md), which lists your model layers.

## Folders that only group files

Folders below a model layer's folder, and any folders under `sources/` and `seeds/`, group files and nothing more. Nimblestax reads them at any depth, and they don't change a table's name, schema or anything else:

```text
systems/square/sources/eu/orders.yaml             # silver.square.orders
domains/sales/models/gold/finance/revenue.yaml    # gold.sales.revenue
```

Because these folders carry no meaning, two files with one name in one source system's or domain's layer would be one table, and fail with [`NSX120`](../reference/rules/nsx120.md).
