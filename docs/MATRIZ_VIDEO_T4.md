# Comparação de vídeo na Tesla T4

[Comparador local com vídeos sincronizados](../outputs/matrix/index.html) · [Painel de quadros](../outputs/matrix/contact.jpg) · [Medições em JSON](../outputs/matrix/summary.json)

[Vídeo lado a lado com três repetições](../outputs/matrix/comparacao.mp4) · [Comparador portátil em ZIP](../outputs/matrix/comparador.zip)

## Protocolo

O carro vermelho deve acelerar para a direita, os pneus precisam tocar a pista molhada e a câmera deve permanecer fixa. Todos os testes usam a mesma foto do motorista gerada pelo FLUX.2 Klein, seed de imagem 4352, com SHA-256 `6839e0411cef8eb5bef4154447c5782ce345b0fe11a6ea86dbbb25139c3768a1`. A seed do vídeo é 4351. As instruções de movimento e o texto negativo estão em [driver_take.py](../tests/gpu/driver_take.py). O mesmo número de seed não implica ruído inicial idêntico entre engines. No modo LightX2V com CFG 1 o texto negativo tem efeito limitado ou nulo.

Cada vídeo tem 33 quadros em 832 × 480 a 16 fps e duração de 2,0625 s, sem áudio. Fixamos essa cadência para comparar os quadros no mesmo instante. O padrão do 5B e do LTX no Studio é 24 fps. As folhas a 30 fps repetem quadros. O deslocamento em pixels corresponde ao centro da região vermelha entre o primeiro quadro e o quadro 17, antes da saída pela borda. A câmera, os reflexos e a mudança de perspectiva podem influenciar a medida. O erro inicial compara os pixels RGB do quadro 1 com a foto de entrada. Nenhuma dessas medidas quantifica realismo ou identidade.

A execução usa o Colab T4 com ComfyUI v0.44.0, ComfyUI-GGUF e pesos fixados no projeto. O teste A14B Q4 rápido veio da rodada anterior com a mesma imagem e parâmetros. Os tempos incluem inicialização, verificação de pesos, reinícios, esperas por arquivos e gravação. O carregamento do cache ocorreu em paralelo no início do lote. Os tempos não servem para isolar o custo de inferência. A memória é o maior valor da placa observado por amostragem a cada três segundos, sujeito a perder picos curtos. O ensaio anterior não tinha esse monitor.

## Como repetir

Use um worker dedicado, pois o A14B reinicia o ComfyUI entre especialistas. Gere a imagem com `python3 tests/gpu/driver_take.py frames outputs/ensaio-motorista` ou reutilize o PNG original. Guarde o mesmo arquivo para toda a matriz. Os comandos abaixo usam a foto escolhida e um diretório novo. Os artefatos em `outputs` ficam fora do Git.

```sh
foto=outputs/ensaio-motorista/frame4352.png
pasta=outputs/matriz-nova
python3 tests/gpu/video_matrix.py "$foto" "$pasta" q6 q8 fp16 q6-euler q6-cfg q6-steps
python3 tests/gpu/video_matrix.py "$foto" "$pasta" ltx ltx-20 ltx-anchor ltx-anchor-20
python3 tests/gpu/video_matrix.py "$foto" "$pasta" a14-fast a14-q3-fast a14-full
```

Para a segunda engine, libere a memória do worker e use um processo separado com PyTorch, Transformers, Diffusers, Accelerate e SentencePiece. O comando baixa um snapshot fixado de LTX-Video 0.9.5 e lê o vocabulário diretamente com SentencePiece. Remova `--download` quando os arquivos já estiverem disponíveis. O relatório usa FFmpeg com drawtext, NumPy e os módulos locais do Studio.

```sh
python3 tests/gpu/ltx_diffusers.py outputs/ltx-095 "$foto" "$pasta" --steps 30 --download
python3 tests/gpu/ltx_diffusers.py outputs/ltx-095 "$foto" "$pasta" --steps 20
python3 tests/gpu/matrix_report.py "$pasta"
```

O [nó do ComfyUI](https://github.com/Comfy-Org/ComfyUI/blob/v0.44.0/comfy_extras/nodes_lt.py) controla a fração de ruído aplicada à referência. A segunda execução usa a [pipeline de vídeo LTX do Diffusers 0.43.0](https://huggingface.co/docs/diffusers/en/api/pipelines/ltx_video), outro empacotamento de pesos, T5 FP16 em vez do FP8 escalado e outro caminho de codificação. A comparação entre engines mede o resultado completo dessas escolhas.

## O que mudou a tomada

- **Q6, Q8 e FP16 do Wan 5B.** UniPC, 20 passos e CFG 5. O erro absoluto médio em relação ao vídeo FP16, calculado sobre os 33 quadros RGB decodificados, foi 10,27 níveis de 255 para Q6 e 7,25 para Q8. Essa medida só indica semelhança com a execução FP16. O para-brisa muda de forma e aparece névoa perto da frente do carro nas três versões. Aumentar a precisão não eliminou esses defeitos.
- **Configurações do Q6.** A variante de 12 passos mantém deslocamento parecido com o controle de 20 até o quadro 17. Trocar UniPC por Euler dá 32 pares ativos mas conserva deformações. CFG 3,5 reduz o deslocamento no primeiro segundo.
- **A14B.** O Q4 com LightX2V é minha escolha para visualizar a arrancada com fundo aproximadamente fixo. O Q3 rápido se aproxima da trajetória com menor volume de pesos, mas perde detalhes na traseira. O Q4 com 20 passos acelera mais e passa a acompanhar o carro com a câmera. Isso contraria a instrução de câmera fixa. O perfil completo também muda CFG, shift e uso de adaptadores. A diferença não pode ser atribuída só ao número de passos.
- **LTX no ComfyUI.** A força original de 0,15 altera as rodas e o motorista logo no primeiro quadro. Com 1,0 e 30 passos, a diferença RGB inicial cai de 7,85% para 2,65% e o deslocamento entre as extremidades passa de −0,75 a +153,69 px. A água continua pouco visível. Foto em movimento agora usa 1,0 para novas gerações LTX. O ajuste avançado permite recuperar 0,15 e as tomadas antigas reabertas recuperam esse valor automaticamente.
- **LTX no Diffusers.** Com 20 e 30 passos o avanço é de cerca de 26 px no clipe inteiro. O início fica quase estático. O pico observado ficou perto de 11,2 mil MiB, abaixo do observado no ComfyUI. A economia de memória, nesta cena, veio acompanhada de pouca aderência à aceleração pedida.

O teste avalia uma cena e uma seed. A escolha para prévias não implica aprovação para produção final. Os resultados não validam cenas de diálogo, oclusões, rosto em primeiro plano, continuidade entre tomadas, áudio ou vídeos longos.

Com 20 passos, a força de 1,0 também recuperou o movimento no LTX do ComfyUI. O carro avançou 46,11 px no primeiro segundo. O corpo do motorista recuou e o para-brisa mudou de forma. Nos dois pares de 20 e 30 passos, a atividade passou de 0 para 32 pares de quadros. Para prévias rápidas desta cena, escolheria Wan 5B Q6 com UniPC, CFG 5 e 12 passos.

## Medições por configuração

O avanço mostra o deslocamento horizontal no primeiro segundo. A coluna de atividade conta pares consecutivos acima do limiar de movimento de um total de 32. O erro RGB mede a diferença inicial em relação à foto. Os identificadores correspondem às pastas do comparador.

| Ensaio | Passos | CFG | Tempo (s) | Pico (MiB) | Pares ativos | Avanço (px) | Erro RGB (%) |
|---|---:|---:|---:|---:|---:|---:|---:|
| a14-fast | 4 | 1 | 461,3 | — | 30 | 99,1 | 2,43 |
| a14-full | 20 | 3,5 | 1955,9 | 12739 | 28 | 238,7 | 2,63 |
| a14-q3-fast | 4 | 1 | 442,8 | 12387 | 30 | 110,3 | 2,36 |
| diffusers-ltx-20 | 20 | 3 | 153,0 | 11165 | 14 | 0,1 | 2,4 |
| diffusers-ltx-30 | 30 | 3 | 172,1 | 11153 | 19 | 3,7 | 2,39 |
| fp16 | 20 | 5 | 249,5 | 14325 | 28 | 62,4 | 2,03 |
| ltx | 30 | 3 | 270,4 | 14371 | 0 | -0,6 | 7,85 |
| ltx-20 | 20 | 3 | 174,4 | 14691 | 0 | -0,6 | 7,87 |
| ltx-anchor | 30 | 3 | 272,5 | 14883 | 32 | 73,8 | 2,65 |
| ltx-anchor-20 | 20 | 3 | 217,3 | 14259 | 32 | 46,1 | 2,63 |
| q6 | 20 | 5 | 534,1 | 13107 | 30 | 72,5 | 2,03 |
| q6-cfg | 20 | 3,5 | 214,6 | 13203 | 28 | 49,9 | 2,03 |
| q6-euler | 20 | 5 | 218,8 | 13189 | 32 | 62,6 | 2,03 |
| q6-steps | 12 | 5 | 166,2 | 13171 | 32 | 73,2 | 2,03 |
| q8 | 20 | 5 | 439,5 | 13201 | 28 | 62,5 | 2,03 |

Os ensaios `ltx` e `ltx-20` usam força de referência 0,15. Os dois `ltx-anchor` usam 1,0, novo padrão para fotos no LTX. O controle fica nas opções avançadas de Foto em movimento. Ao reabrir uma criação antiga do LTX sem esse parâmetro, o Studio recupera 0,15.

## Resolução e fotografia de produto

Os pares abaixo usam Wan 2.2 A14B Q4_K_S, LightX2V, quatro passos, CFG 1, seed 4351, 33 quadros a 16 fps, sem áudio. Mantivemos os mesmos arquivos de entrada, enquadramento e textos dentro de cada par. Os clipes menores foram gerados em T4. As sessões T4 terminaram durante as tentativas HD, sem causa comprovada. Os clipes maiores foram concluídos na L4 com decodificação em blocos de 512 px e sobreposição de 64 px. Isso impede isolar o efeito da resolução e comparar tempos como se fossem da mesma GPU.

| Cena | Entrada | Saída | GPU | Tempo (s) | Pico observado (MiB) | Pares ativos | Erro RGB inicial |
|---|---|---|---|---:|---:|---:|---:|
| Carro, rodada anterior | 832 × 480 | 832 × 480 | T4 | 461,30 | — | 30/32 | 2,43% |
| Carro | 832 × 480 | 1248 × 720 | L4 | 272,65 | 13458 | 32/32 | 1,41% |
| Perfume | 1536 × 864 | 768 × 432 | T4 | 402,04 | 12133 | 21/32 | 0,65% |
| Perfume | 1536 × 864 | 1280 × 720 | L4 | 290,06 | 13618 | 23/32 | 0,49% |

[Carro em duas resoluções](../outputs/hd/carro.mp4) · [Perfume em duas resoluções](../outputs/hd/perfume.mp4) · [Antes e depois da composição](../outputs/hd/antes-depois.mp4) · [Filme final do produto](../outputs/hd/perfume-final.mp4)

Os vídeos de comparação repetem a tomada três vezes. O menor foi ampliado com Lanczos apenas para exibição. Nenhuma das quatro entregas acionou o detector de quadros pretos ou congelados. No carro, o primeiro quadro HD se aproxima mais da entrada. A forma do para-brisa ainda muda durante a aceleração. No perfume, a água passa em frente ao frasco. Em HD, a linha de água fica ainda mais evidente. A foto inicial mais fiel não garante que o movimento siga o pedido.

Para este anúncio com câmera fixa, combinamos a foto original com a região da água do vídeo HD. A transição começa a 79,6% da altura e termina a 83,5%. Uma gota sintética com reflexos e desfoque de movimento chega à água no quadro de índice 7. O reflexo e o respingo vêm do Wan. O acabamento depende da posição do produto e do instante de impacto desta tomada. É um experimento local, sem detecção automática de objetos no Studio.

Em Foto em movimento, selecionar A14B Q4 libera os atalhos 16:9 e 26:15. Ambos definem tamanho personalizado, 2 s, 16 fps e LightX2V. A geração continua manual. Para T4, prefira 832 × 480 enquanto a estabilidade em HD permanecer incerta. O saldo da L4 passou de 320,00 para 319,42 unidades.

### Reprodução

Use um worker dedicado e uma pasta de saída nova. Para a comparação de resolução, use o script abaixo em vez do relatório anterior, que rastreia a pintura vermelha em 832 × 480.

```sh
p=outputs/resolucao
python3 tests/gpu/driver_take.py frames "$p"
python3 tests/gpu/driver_take.py product "$p"
python3 tests/gpu/video_matrix.py "$p/frame4352.png" "$p" a14-fast driver-hd
python3 tests/gpu/video_matrix.py "$p/frame5261.png" "$p" product-low product-hd
python3 tests/gpu/compare_resolution.py "$p/a14-fast" "$p/driver-hd" "$p/carro.mp4"
python3 tests/gpu/compare_resolution.py "$p/product-low" "$p/product-hd" "$p/perfume.mp4"
python3 tests/gpu/product_finish.py "$p/frame5261.png" "$p/product-hd/wan.mp4" "$p/final.mp4" --drop
```

O teste aplica o orçamento conservador de VRAM da T4 aos grafos. Para essas dimensões, a L4 de 22,5 GiB recebe as mesmas operações. O script usa as versões do worker instalado. Para comparar a mesma entrada entre máquinas, copie os PNGs em vez de regenerá-los.

A [rodada de 81 quadros](TOMADAS_81_QUADROS.md) compara duração e direção de cena com o A14B Q4.
