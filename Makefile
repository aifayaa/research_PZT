.PHONY: check python-check web-check

check: python-check web-check

python-check:
	cd SLM_PZT_Receipes && python3 -m unittest tests.test_pzt_core_canonicalize_ingredients tests.test_pzt_core_canonicalize_operations tests.test_pzt_levenshtein_contract tests.test_pzt_transfer_v2_corpus_runner

web-check:
	cd SLM_PZT_Receipes && npm run check && npm run build
