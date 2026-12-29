# Screenshots

Used by the top-level `README.md`. Filenames are fixed: replace the files in place, or the
README's links break.

| File | Page | Window |
|---|---|---|
| `overview.png` | `/us` | 1360 x 960 |
| `stock.png` | `/us/research/SHOPCO` | 1360 x 1450 |
| `holdings.png` | `/us/holdings` | 1360 x 900 |
| `analysis.png` | `/us/analysis` | 1360 x 1000 |
| `plan.png` | `/us/plan` | 1360 x 1000 |
| `research.png` | `/us/research` | 1360 x 1100 |
| `value.png` | `/us/value` | 1360 x 900 |
| `lynch.png` | `/us/lynch` | 1360 x 820 |
| `neff.png` | `/us/neff` | 1360 x 1000 |

Take them from a **separate clone running the demo**, never from the folder holding your
own data:

```bash
git clone . /tmp/trans-shots && cd /tmp/trans-shots
./run.sh --demo
./run.sh 8790          # any spare port
```

Do not capture **Sync & cost**, even from the demo: it lists the backups in your own Drive
folder, with their dates and sizes.

Any browser will do. Chrome can take them without opening a window:

```bash
google-chrome --headless=new --hide-scrollbars --force-device-scale-factor=1.5 \
  --virtual-time-budget=9000 --window-size=1360,900 \
  --screenshot=docs/images/overview.png http://127.0.0.1:8790/us
```
