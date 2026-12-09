PY ?= python3
export PYTHONPATH := src

test:
	$(PY) -m unittest discover -s tests -v

demo:
	$(PY) -m skypoints.pipeline --members sample_data/members_20240115.txt \
	  --redemptions sample_data/redemptions_20240115.json --out out --as-of 2024-01-15
