# Pyxel Oracle

Pyxel Oracle is a creative workflow workspace with a React interface and a Python API. It brings diagram generation and refinement, media generation, and longer narrative planning into one local application.

| Area | Start with |
| --- | --- |
| React workspace | [pyxel_frontend/src/App.jsx](pyxel_frontend/src/App.jsx) |
| API and job orchestration | [api.py](api.py) |
| Story planning | [movie_agents](movie_agents/) and [manga_agents](manga_agents/) |
| Configuration | [model configuration template](configs/model_config.template.yaml) |

## Run locally

Use Python 3.11 and Node.js. Install the backend requirements in a Python virtual environment:

```sh
python -m pip install -r requirements_server.txt -r requirements.txt
python -m uvicorn api:app --host 127.0.0.1 --port 8000
```

Open a second terminal in `pyxel_frontend`, run `npm ci` and `npm run dev`, then open the address printed by Vite. Its development proxy sends API requests to port 8000.

Copy the model configuration template to `configs/model_config.yaml` for local model preferences. Set credentials in your own environment only for the providers you intend to use. Optional media workflows also require their respective provider accounts and runtime dependencies. This source snapshot is intended for local development.

## Attribution

Pyxel Oracle extends work from [PaperBanana](https://github.com/dwzhu-pku/PaperBanana), including its diagram generation pipeline. See the [Apache 2.0 license](LICENSE).
