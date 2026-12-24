# Revisão pré-commit — V9 P0 (dono único do worker e falsos sucessos)

Base: `64998ff` (= `origin/main`). Árvore local, **sem commit e sem push**. Nenhuma GPU, nenhuma suíte completa. PC local CPU 3,7 GB, um pytest por vez.

## Conteúdo do pacote
| Arquivo | O que é |
|---|---|
| `00-head.txt` | HEAD base |
| `01-diff-check.txt` / `01b-diff-check-novos.txt` | `git diff --check` dos rastreados (exit 0) e dos 22 novos (0 linhas com problema) |
| `02-diff-stat.txt` | 14 arquivos rastreados, +249 / −57 |
| `03-status.txt` / `03b-check-ignore.txt` | status completo; nenhum dos 22 novos é ignorado pelo `.gitignore` |
| `04-patch-rastreados.diff` | patch integral dos 14 arquivos modificados |
| `05-novos-arquivos.diff` | conteúdo integral dos 22 arquivos novos |
| `06-sha256.txt` | hash dos dois patches |

Varredura de segredos (`hf_…`, `gradio.live/…`, `bearer=…`) nos dois patches: 0 ocorrências. Sem `.env`, sem mídia, sem `tests/gpu/out*`.

## 1. `cf_worker.hold()` — escopo e reentrância
- `threading.RLock` + `_owner{thread, depth}`. Reentrante na mesma thread: `run` → `ensure_up`/`restart_if_bloated` → `restart` → `hold` não trava; o A14B segura por fora e o `run` interno reentra.
- `busy()` lê `_owner["thread"]` sem lock; só é escrito por quem segura o lock. Leitura atrasada de um instante não causa dano (usado só pela guarda do LLM).
- Espera: tenta sem bloquear; se ocupado, chama `progress("Aguardando outro job do ComfyUI terminar")` a cada 2 s. No contexto do `Manager`, `progress` chama `check()`: **cancelar durante a espera sai sem tomar o worker** (teste R1). No modo clássico (Gradio), não há cancelamento: espera até o dono terminar.
- Exceção dentro do bloco: liberado no `finally`. Exceção no `progress` antes de adquirir: `_owner` não é tocado.
- **Escopo do lock = um processo Python.** No Colab, `studio_app.py` monta o `cf_api` no mesmo processo: coberto. Se alguém rodar `cf_engine.py` **e** `studio_app.py` ao mesmo tempo contra o mesmo worker, os dois processos não se veem. Não é o uso do notebook; fica registrado como limite (um lock de arquivo resolveria, não feito).
- Tempo máximo segurando: o dono segura durante `collect` (teto 3600 s, `stall` 900–2400 s). Quem espera vê o motivo.

## 2. Atomicidade do A14B
`run_a14b_staged` segura o worker em volta de: `restart_if_bloated` → estágio 1 → `restart` → estágio 2. Nenhum outro chamador entra entre os estágios. Cancelar entre estágios: `ctx.check()`. Reinício falho: worker morto → `JobError` (o `.latent` fica salvo); worker vivo mas sem comando conhecido → segue com `/free` e **diz** no progresso. Os dois ramos têm teste (`test_wan`).

## 3. Acessos ao worker fora da trava (inventário)
| Acesso | Onde | Concorre com um job? |
|---|---|---|
| `/interrupt` com `prompt_id` | `Manager.cancel`, `Control.cancel`, `collect` (stall) | Não: ComfyUI 0.44 (`server.py` `post_interrupt`) só interrompe se aquele id estiver rodando |
| `/interrupt` **sem** id | era chamado ao cancelar um job ainda na espera | **Achado R1, corrigido**: agora só com id |
| `/queue {clear}` + `/interrupt {}` | `clear_orphans`: `studio_app.py:998` e `cf_engine.py:22` (arranque, antes de qualquer job) e `Manager.clear_queue` (botão «limpar fila») | No arranque, não há job. **«Limpar fila» interrompe também um job do modo clássico**: é ação explícita do usuário de parar tudo; mantido, registrado |
| `/free` | guarda do LLM ao acordar (recusada enquanto `busy()`), ferramenta `free_memory` do agente, `cf_apps.py:341` | Não interrompe: `post_free` só liga uma flag que o `prompt_worker` trata **entre** prompts (`main.py:417`) |
| `/history`, `/view`, `/object_info`, `/system_stats` | «Retomar coleta», `/system`, captura | Só leitura |
| `cf_worker.capture` / `find` / `rss_gb` | `cf_api`, `/system` | Só `/proc` |

## 4. `cf_jobs.Effect` — contrato
- Mídia: o runner devolve arquivos **dentro da pasta de saída**; lista vazia, `None`, arquivo inexistente ou fora da pasta → `falhou` com motivo; descartes parciais aparecem na mensagem.
- `Effect(note, kind)`: `kind ∈ {"effect","text","json"}` (outro valor → `ValueError`). Snapshot e HTTP ganham `outcome` (`"media"` ou o kind).
- **Achado R2, corrigido**: o patch anterior fazia um DAG cujo passo final é só `value` (ex.: `text_list`, `resolution_plan`) falhar. `cf_dag.job_result(run)` devolve arquivos; senão `Effect("text"|"json")` com a contagem (os valores ficam no registro da execução); senão `[]` → falha. Usado nos 3 runners de DAG do `cf_api` e no do agente.
- Texto/JSON gravado como arquivo (`.txt`, `.json`) já é aceito como `kind: "file"`.
- `Effect("effect")` só nos 6 instaladores, que conferem o efeito (SHA-256 / download). Risco residual: um runner futuro pode devolver `Effect` sem conferir nada; o contrato depende de revisão.

## 5. `cf_comfy_check.py` não precisa da trava
- Único importador: `tests/test_comfy_real.py` (`grep` em todo o repositório, notebook incluído).
- Aponta para um ComfyUI **de rascunho**: `CLONFIELD_COMFY_CPU_URL` ou `127.0.0.1:8199`/`8299`, nunca o `:8188` do worker; nenhum código de produto o chama.
- **Seria perigoso** se apontado para o worker real: `_cancel` manda `/interrupt` sem id e `/queue {clear}`. Recomendação (não implementada, por ser mudança fora do pedido): recusar `url == cf_workflows.SERVER`.

## 6. Testes — executados nesta revisão (após R1/R2), um por vez
| Arquivo | Resultado | Pulados e motivo |
|---|---|---|
| `tests/test_worker_lock.py` (novo) | 11 passed | — |
| `tests/test_agent_api.py` | 6 passed | 1: sem llama-server (`:92`) |
| `tests/test_agent.py` | 16 passed | 2: sem llama-server (`:136`, `:148`) |
| `tests/test_chat.py` | 7 passed | 2: sem modelo local (`:133`, `:146`) |
| `tests/test_dag.py` | 10 passed | — |
| `tests/test_llm_release.py` | 14 passed | — |
| `tests/test_wan.py` | 40 passed | — |
| `tests/test_worker_restart.py` | 5 passed | — |
| `tests/test_recipes_api.py` | 4 passed | — |
| `tests/test_myflows.py` | 8 passed | — |
| `tests/test_seethrough.py` | 2 passed | 3: sem ComfyUI com See-through em `:8188` |
| `tests/test_upscalers.py` | 0 passed | 1: sem `torch` no venv local — **o caminho do SeedVR2 sob a trava NÃO foi exercitado** |
| `tests/test_comfy_real.py -k latent` | 1 passed (ComfyUI 0.44 real em CPU) | 37 desmarcados, não rodados |

Os **11 pulados não contam como aprovados**. Prova antes/depois: corrida (P0-001) e cancelamento (R1) falham com o código antigo e passam com o novo.
**Não executado:** suíte completa, Playwright, `test_faceswap`, `test_live`, `test_resilience_live`, qualquer GPU. O `cf_lab_ui.py`/`studio_app.py` (modo clássico) não tem teste de UI: estão cobertos porque chamam `cf_workflows.run`, que agora segura a trava.

## 7. Arquivos do commit proposto (36)
Modificados (14): `CLAUDE.md`, `cf_agent.py`, `cf_api.py`, `cf_apps.py`, `cf_dag.py`, `cf_jobs.py`, `cf_seedvr2.py`, `cf_wan.py`, `cf_worker.py`, `cf_workflows.py`, `docs/VALIDACAO_GPU.md`, `tests/test_agent_api.py`, `tests/test_llm_release.py`, `tests/test_wan.py`.
Novos (22): `tests/test_worker_lock.py`, `tests/agent_eval/agent_full.py`, `docs/V9_STATUS.md`, `docs/V9_EVIDENCE_INDEX.md`, `docs/evidence/V9-P0-001-{antes,depois}.txt`, `docs/sources/INDEX.md`, `docs/sources/V9-SRC-001..015.md`.
Sugestão: commit isolado com tudo acima (P0 + recibos), ou dois commits (código/testes; docs/fontes) se preferir revisar as fontes à parte.
