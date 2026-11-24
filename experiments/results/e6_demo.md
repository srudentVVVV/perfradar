**E6.** Демо в CI: репозиторій `perfradar-demo` (46 комітів, 3 навмисні регресії, бенчмарки pytest-benchmark).

| Бенчмарк | Винний коміт (№) | τ̂ | t_alarm | Затримка від коміту | Ефект | p-value | Кандидатів | Місце винного коміту |
|---|---|---|---|---|---|---|---|---|
| test_dedupe | dedupe: simplify implementation, drop helper set (32) | 32 | 35 | 3 | +7517.0 % | 1.7e-05 | 5 | **1** |
| test_sort_records | records: defensive copy of input records (39) | 40 | 43 | 4 | +61.5 % | 7.2e-04 | 5 | **1** |
| test_tokenize | tokenize: validate tokens against the allowed alphabet (24) | 24 | 27 | 3 | +213.9 % | 9.1e-04 | 5 | **1** |

Параметри детектора за замовчуванням (W = 40, h0 = 4.0); ваги R(c) за замовчуванням; мапінг компонентів — `demo/components.yaml`.
