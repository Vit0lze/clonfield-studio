# O que muda em cinco segundos

Nesta rodada, o Wan 2.2 A14B Q4_K_S gerou clipes de 832 × 480 com 81 quadros nativos a 16 fps. São 5,0625 s, sem áudio, repetição ou interpolação. Usamos a T4, ComfyUI 0.44.0, LightX2V, quatro passos, CFG 1, shift 5 e seed de vídeo 4351. Os arquivos locais estão em `outputs/h3` por conveniência. **Todos os vídeos desta rodada são do Wan.**

## O que os controles permitem concluir

- **Carro.** O controle tem 33 quadros. O novo ensaio mantém a foto FLUX 4352, prompt, sampler, seed e resolução. Só o comprimento do latente muda no grafo. A dimensão do ruído também muda, portanto os primeiros 33 quadros não precisam coincidir.
- **Retrato.** A referência FLUX 8154 mostra uma mulher num ponto de ônibus à beira-mar. A versão A pede uma piscada antes da virada e do sorriso. A versão B dá um motivo à reação e pede que os olhos acompanhem alguém antes de a cabeça virar. Só o texto positivo muda no grafo. Este teste avalia o conjunto de instruções de cada versão. Uma cena e uma seed não medem a taxa de sucesso.
- **Campo Evitar.** O [código do ComfyUI 0.44.0](https://github.com/Comfy-Org/ComfyUI/blob/v0.44.0/comfy/samplers.py#L610-L615) dispensa o ramo negativo com CFG 1 por padrão. O [fluxo rápido do Wan](https://github.com/Comfy-Org/workflow_templates/blob/main/templates/video_wan2_2_14B_i2v.json) fixa esse valor. Em Foto em movimento, o Studio preserva o texto e sinaliza quando ele fica sem efeito. A receita de quatro passos continua sendo uma opção de geração rápida.

## Resultados na T4

| Tomada | Tempo total | Pico da placa observado | Pares com movimento |
|---|---:|---:|---:|
| [Retrato A](../outputs/h3/portrait-81/wan.mp4) | 21 min 54 s | 13479 MiB | 69/80 |
| [Retrato B](../outputs/h3/portrait-directed-81/wan.mp4) | 22 min 33 s | 12133 MiB | 79/80 |
| [Carro](../outputs/h3/driver-81/wan.mp4) | 22 min 35 s | 12133 MiB | 78/80 |

O tempo inclui verificação dos pesos e reinício do ComfyUI. O pico foi amostrado a cada três segundos. A quantidade de pares ativos não mede realismo. Não houve alerta automático de quadro preto ou congelamento. A inspeção visual encontrou os problemas abaixo mesmo assim.

[Retratos sincronizados](../outputs/h3/retratos.mp4) · [Comparação do carro até 2 s](../outputs/h3/carros.mp4) · [Arquivos de revisão](../outputs/h3/wan-81.zip)

1. Na versão A, os olhos permanecem fechados por mais de um segundo. Em B, o fechamento ocorre por volta de 1,4 s e dura poucos quadros. A expressão é mais convincente, mas o modelo incluiu outra mulher à direita ao ler a referência à amiga. A personagem principal volta a olhar para a direita no fim. Conferimos que os PNGs são idênticos e que só o texto positivo mudou nos grafos salvos. [O corte 4:5](../outputs/h3/retrato-4x5.mp4) usa os 81 quadros de B com o filtro FFmpeg `crop=384:480:178:0`, sem retoque ou mudança de velocidade. A próxima tentativa para um único rosto deve descrever o olhar em direção à lente sem nomear outro personagem.
2. O carro sai pela direita na versão curta. Na longa, a tomada muda para uma perspectiva traseira e acompanha o carro, contrariando a câmera fixa. O para-brisa muda de forma e a água continua pouco convincente. Aumentar a duração alterou a trajetória. Para controlar o percurso, testar uma referência de movimento e medir o deslocamento de pontos fixos do fundo.
3. A versão B é a melhor prévia de atuação das duas. A amostra não permite atribuir o problema de geometria à quantização ou concluir que outro modelo o resolve.

## Como reproduzir

No Studio, selecione Foto em movimento, Wan A14B Q4 e o atalho de 5 s. Para reproduzir os ensaios em um worker dedicado com os mesmos prompts, use os comandos abaixo. A execução reinicia o ComfyUI entre os dois especialistas do Wan.

```sh
out=outputs/ensaio-81
python3 tests/gpu/driver_take.py portrait "$out"
python3 tests/gpu/driver_take.py frames "$out"
python3 tests/gpu/video_matrix.py "$out/frame8154.png" "$out" portrait-81 portrait-directed-81
python3 tests/gpu/video_matrix.py "$out/frame4352.png" "$out" driver-81
```

Os comandos para gerar as imagens podem ser omitidos caso os PNGs originais sejam reutilizados. A [matriz de 33 quadros](MATRIZ_VIDEO_T4.md) contém os testes de quantização e resolução anteriores.

## O que se sabe sobre o MiniMax H3

A [MiniMax](https://design.minimax.io/h3) registra uso em 12 GB de VRAM com quantização e recomenda 32–64 GB de RAM de sistema para descarregamento de camadas. O [ensaio comunitário na T4](https://gist.github.com/hirokazu/f94c539ba208784c9ec9cfc18acffd73) separa codificação, difusão e decodificação. O teste publicado é de texto para vídeo. Não equivale a um teste com a foto acima.

A T4 desta rodada foi alocada nos EUA. A [licença dos pesos](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE) exclui os EUA da autorização padrão. Não foram baixados pesos do H3. O exportador abaixo monta um grafo API local para ComfyUI, sem download ou execução. Confira a licença e a localização do worker antes de usar os pesos.

```sh
python3 tests/gpu/h3_workflow.py retrato.json --first-frame frame8154.png --seconds 5 \
  --prompt "A woman recognizes a friend beside the lens and smiles softly. Natural coastal wind and distant surf."
```

O arquivo usa FL2VA W6A8, Qwen3-VL NVFP4, Turbo de oito passos, VAEs de vídeo e áudio, 864 × 480 e 124 quadros a 24 fps. É uma configuração experimental baseada no [benchmark do ComfyUI](https://github.com/Comfy-Org/workflow_templates/blob/main/benchmarks/video_minimax_h3_t2v.json) e na [documentação do modelo](https://docs.comfy.org/tutorials/video/minimax/minimax-h3). Os 16 tipos de nó e os nomes dos campos foram conferidos no catálogo do ComfyUI. O grafo pressupõe arquivos já instalados e uma foto em input. Não implementa os três processos do notebook. Esta rodada na T4 ficou restrita à exportação. A rodada seguinte gerou três [tomadas reais de H3 na L4](H3_MOVIMENTO.md), incluindo um retrato com a mesma foto e o mesmo texto do Wan B.
