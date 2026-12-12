# Shop

This repository contains the order API, price service and synthetic traffic client.
The server uses Python 3.9+ and the standard library. Run the tests and build
the image from a clean checkout.

```sh
python3 -m unittest -v
docker build --build-arg COMMIT_SHA="$(git rev-parse HEAD)" -t shop .
```

Start the same image with `pricing`, `orders` or `load` as its argument.
Each process serves `GET /ready` and `GET /metrics` on port 8080.
Set `PRICING_URL` and `ORDERS_URL` to the corresponding HTTP origins.
The API accepts `POST /orders` with a JSON body such as `{"items":[1,2,3]}`.
Amounts are integer cents. A price request uses `POST /prices` with the same body.
Mount a writable log directory at `/logs` for user 10001.

For a local run without containers, set `HOST=127.0.0.1`, give each process
its own `PORT`, set `LOG_DIR` to a writable directory and `COMMIT_SHA` to
the current revision. Start with `python3 service.py pricing`, then launch
the order API and load client in separate terminals.
