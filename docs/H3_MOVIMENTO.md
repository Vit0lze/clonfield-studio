# MiniMax H3 e Wan em movimento

Este ensaio usa fotos geradas pelo ClonField. Os originais H3 em `outputs/motion` têm 124 quadros de 864 × 480 a 24 fps, 5,17 s e áudio AAC estéreo a 32 kHz. O [ensaio anterior do Wan](TOMADAS_81_QUADROS.md) produziu 81 quadros de 832 × 480 a 16 fps, 5,06 s sem áudio. Os arquivos de mídia ficam fora do Git.

## Como assistir

Comece por `portrait-match-compare.mp4`. À esquerda está o Wan, à direita o H3. O áudio vem do H3. Os comparativos usam uma linha do tempo de 48 fps para repetir cada quadro do Wan três vezes e cada quadro do H3 duas vezes. Terminam junto com a tomada mais curta. Os MP4 individuais preservam os quadros e o som originais. As folhas `all.jpg` amostram a reprodução a 30 fps, com repetições. Para medir eventos, use os quadros nativos.

- **Retrato, mesma direção** — `H3-mesmo-prompt.mp4`. O texto descreve uma amiga ao lado da lente. O Wan põe uma segunda mulher à direita. No H3 a protagonista permanece sozinha. O olhar muda nos primeiros 0,5 s e a cabeça acompanha no primeiro segundo. O sorriso só aparece perto de 2,9 s e se mantém até o fim. A pausa antes do sorriso ainda dá um ar ensaiado. Tempo de execução de 241 s.
- **Retrato, nova direção** — `H3-retrato.mp4`. O texto pede uma olhada na lente, um sorriso curto e a volta ao mar. A virada ocorre em uma fração do plano. Ao voltar, os olhos ficam quase fechados por cerca de três quadros (0,13 s). O sorriso é mais aberto do que o pedido e a pele perde textura. Tempo de execução de 209 s.
- **Carro** — `H3-carro.mp4`. A direção pede partida, aceleração, saída pela direita em três segundos e câmera fixa na estrada. O carro sai por volta de 3,45 s e sobram cerca de 1,7 s de estrada vazia. O para-brisa muda de formato e há pouca água projetada pelos pneus. Tempo de execução de 245 s.

A foto, o texto e o número da seed (4351) coincidem no primeiro par. O número igual não produz o mesmo ruído em arquiteturas distintas. Mudam modelo, quantização, sampler, passos, resolução, cadência e hardware. Os outros dois pares mudam também a direção. Uma única seed por cena serve para selecionar candidatos, sem estabelecer superioridade geral.

## Trajetória e som

Deslocamento horizontal do centro dos pixels vermelhos entre amostras, em pixels. O medidor descarta amostras em que a pintura encosta na borda ou some.

| Tomada | 0–0,5 s | 0,5–1 s | 1–1,5 s | 1,5–2 s |
|---|---:|---:|---:|---:|
| Wan | 4,8 | 12,1 | 19,8 | 29,0 |
| H3 | −0,5 | 11,2 | 70,3 | 130,5 |

No Wan a câmera acompanha o carro e os avanços ficam entre 31,6 e 32,7 px por meio segundo de 2 a 4 s. No H3 a câmera permanece quase fixa. Perspectiva, deformação do veículo e movimento de câmera afetam a leitura. Para inferir velocidade física seria necessário calibrar a cena.

No carro do H3, o nível RMS passa de −33 dBFS no primeiro meio segundo a −14,8 dBFS entre 3 e 3,5 s e recua para −32,7 dBFS entre 4,5 e 5 s. No retrato com nova direção a média do clipe é −42,7 dBFS. A análise mede a energia do áudio e a duração das faixas. Falta avaliar por escuta a verossimilhança do som.

## Reprodução em worker autorizado

O teste privado usou uma L4 em Singapura com ComfyUI 0.44.0. Os tempos medem a execução no worker, excluindo provisionamento e download. O H3 permanece experimental, sem ativação no Studio. Verifique a [licença dos pesos](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE) para o local e a finalidade de uso.

O worker precisa estar ativo com os [cinco pesos desta revisão](https://huggingface.co/Comfy-Org/MiniMax-H3/tree/4b53a35191437de05370da548e59aeabe2a5a09a) nos diretórios do ComfyUI. A configuração usa FL2VA W6A8 pruned, Qwen3-VL 32B NVFP4 AWQ, VAEs de vídeo INT8 e áudio FP32, LoRA Turbo v1, oito passos, `res_multistep` e scheduler `simple`. Consulte também o [guia do ComfyUI](https://docs.comfy.org/tutorials/video/minimax/minimax-h3).

Execute na raiz do repositório com as entradas do ensaio anterior e diretórios de saída novos. Os scripts preservam foto, grafo, vídeo e hashes SHA-256. O comando de medição requer NumPy, FFmpeg e ffprobe.

```sh
prompt=$(python3 -c 'import json; print(json.load(open("outputs/h3/portrait-directed-81/run.json"))["prompt"])')
python3 tests/gpu/h3_take.py outputs/h3/frame8154.png outputs/mesma-direcao --prompt "$prompt"
python3 tests/gpu/h3_take.py outputs/h3/frame8154.png outputs/retrato
python3 tests/gpu/h3_take.py outputs/driver/flux.png outputs/carro --car
python3 tests/gpu/road_motion.py outputs/carro/h3.mp4
python3 tests/gpu/road_motion.py outputs/h3/driver-81/wan.mp4
bash tests/gpu/compare_h3.sh outputs/h3/portrait-directed-81/wan.mp4 outputs/mesma-direcao/h3.mp4 outputs/comparacao.mp4
```

O script separado `tests/gpu/hunyuan_take.py` prepara um teste futuro com HunyuanVideo 1.5. Somente o grafo e seus parâmetros passaram por testes locais. Nenhum vídeo deste ensaio veio desse modelo.
