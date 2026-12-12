# Selecionar e editar um objeto

Em **Apps → Selecionar objeto**, envie um MP4 curto e desenhe uma caixa justa ao redor de um único objeto no primeiro quadro. Gere a máscara e confira se a silhueta acompanha o objeto. A caixa é usada uma vez. O modelo SAM 2.1 Tiny acompanha os quadros seguintes. Se o objeto sair do quadro ou ficar oculto, confira a máscara antes de gastar GPU.

As três ações abaixo levam o original e a máscara para a próxima ferramenta.

| Ação | Efeito |
| --- | --- |
| Ajustar cor em CPU | Gira a matiz dos pixels brancos da seleção e ajusta a saturação. Pode afetar vidros, rodas e reflexos dentro da silhueta. |
| Trocar fundo com esta máscara | O Chroma mantém a área branca e usa o fundo escolhido no restante da cena. |
| Editar objeto com VACE | O modelo gera conteúdo para a área branca. Descreva a aparência final da cena. O exterior é recomposto a partir da tomada original. |

Em **Editar objeto** ou **Ajustar cor do objeto**, use **Salvar nos Ativos e abrir Cinema**. A tomada passa a ficar disponível na biblioteca. Escolha o projeto e insira a versão desejada na montagem.

## Limites da primeira versão

- MP4 de 2 a 81 quadros, de 1 a 60 fps constantes, dimensões pares até Full HD, pixels quadrados e sem rotação pendente. Use o mesmo tamanho e ritmo para uma máscara externa. Todas as entradas precisam estar disponíveis no Studio durante a edição.
- O VACE usa dimensões múltiplas de 16 e comprimento 4n+1. A resolução de trabalho é limitada pelo equivalente a 33 quadros em 832 × 480. O lado menor precisa ter 128 pixels nessa resolução. O último quadro é repetido quando necessário e o excedente é retirado na montagem.
- O recorte da edição tem limite rígido de 50% na máscara. Elementos novos não ultrapassam o contorno. A montagem restaura o formato original, recodifica o vídeo em H.264 e a primeira faixa de áudio, se houver, em AAC. A compressão e a conversão de cor podem mudar pixels no exterior.
- A seleção acompanha um objeto por vez. Não há garantia de reconstrução da identidade. Confira rodas, bordas, sombras e reflexos antes de aprovar.

## Ambiente

A instalação local usada no teste isolou o SAM do ComfyUI. A partir da raiz do Studio, com FFmpeg, FFprobe e uv instalados, rode uma vez.

```sh
uv venv --python 3.12 outputs/sam2-env
uv pip install --python outputs/sam2-env/bin/python --torch-backend cpu -r requirements-sam2.txt
```

Em um Colab com PyTorch e torchvision compatíveis já instalados, use um ambiente que possa reutilizar a CUDA do runtime.

```sh
uv venv --seed --system-site-packages outputs/sam2-env
outputs/sam2-env/bin/python -m pip install -r requirements-sam2.txt
```

O Studio procura o interpretador em `CLONFIELD_SAM_PYTHON`, depois em `outputs/sam2-env/bin/python` e por fim usa o próprio Python. A primeira execução precisa acessar os pesos do [SAM 2.1 Tiny](https://huggingface.co/facebook/sam2.1-hiera-tiny/tree/de431c4043854a71d8101e17995dfe596bf101a5). O processo sai depois da geração. Não instale a versão fixa do Transformers no ambiente global do Colab, pois outros pacotes podem exigir uma versão diferente do Hugging Face Hub.

O VACE requer o worker ComfyUI v0.44.0 com os nós nativos de vídeo, máscara e [WanVaceToVideo](https://github.com/Comfy-Org/ComfyUI/blob/v0.44.0/comfy_extras/nodes_wan.py). A preparação em `cf_vace.py` verifica os pesos do [Wan 2.1 VACE 1.3B](https://huggingface.co/Comfy-Org/Wan-2.1/tree/d6258323e18f14c60d37899da97ca555f3118259), UMT5 e VAE. O conjunto ocupa aproximadamente 11,3 GB em disco. Confira também o [projeto VACE](https://github.com/ali-vilab/VACE) e o [SAM 2](https://github.com/facebookresearch/sam2).


## Ensaio com o conversível na T4

Usamos o [vídeo de referência gerado pelo Studio](../outputs/t4-stage1/wide/wan.mp4), 832 × 480, 33 quadros a 16 fps. A seleção normalizada começou em x = 0,15 e y = 0,41, com largura de 0,55 e altura de 0,36. A máscara veio do SAM 2.1 Tiny executado na T4. O VACE usou 20 passos, CFG 5, seed 4351 e o grafo de `cf_vace.py`. O prompt foi `A bright cobalt blue classic convertible with shiny blue paint, chrome bumpers and black tires drives to the right on the coastal highway. Cinematic, realistic photography.` O negativo foi `red, distorted, blurry, text`.

O ComfyUI registrou 371,27 s de execução do grafo, sem os downloads. Uma amostra de memória no fim da execução chegou a 13.847 MiB. O ajuste em CPU usou matiz −120° e saturação 1. As duas edições conservaram 33 quadros, com variação em 32 pares e sem saltos de brilho marcados. A diferença absoluta média RGB em relação ao vídeo inicial foi calculada nos quadros nativos, separando interior e exterior pelo canal vermelho da máscara acima de 127.

| Método | Dentro da seleção (0–255) | Fora da seleção (0–255) | Observação |
| --- | ---: | ---: | --- |
| [CPU](../outputs/region/blue.mp4) | 46,33 | 1,09 | Preservou melhor o desenho da carroceria. O ajuste de tom também afetou reflexos e cromados. |
| [VACE](../outputs/region/vace.mp4) | 77,79 | 1,10 | Recriou a pintura, o para-brisa e detalhes das rodas. A cor ficou mais saturada. |

A [comparação em vídeo](../outputs/region/comparacao.mp4) e as folhas a 30 fps da [máscara](../outputs/region/mask-30fps.jpg), do [ajuste de cor](../outputs/region/blue-30fps.jpg) e do [VACE](../outputs/region/vace-30fps.jpg) ficam em outputs, fora do Git.

A inferência do SAM e a do VACE foram executadas por scripts no Colab. A composição final usou o módulo do Studio localmente. O teste de navegador usou SAM real em CPU com cinco quadros, verificou o envio dos dois vídeos para VACE e Chroma, processou a cor em CPU e abriu o Cinema após a publicação do ativo. O teste automatizado do endpoint VACE simula a geração, com arquivos reais na entrada, na composição e na publicação. O clipe de demonstração é silencioso. O teste de áudio usa um tom sintetizado.

## Retocar uma máscara

Em **Selecionar objeto**, abra **Retocar máscara** depois da segmentação. Também é possível começar em **Apps → Retocar máscara** com dois vídeos sincronizados. A prévia em verde mostra a região que será alterada na edição de objeto ou preservada na troca de fundo.

1. Confira a lista de avisos da entrada. Clique em um aviso para ir ao quadro. A revisão assinala quadros vazios, mudanças de área de pelo menos três vezes e deslocamentos do centro superiores a 0,25 na imagem normalizada. Uma saída de cena ou um corte podem acionar o aviso.
2. Escolha **Incluir** ou **Excluir**, ajuste o raio e defina a duração antes de pintar. A contagem começa no quadro atual. Para corrigir um quadro, mantenha a duração em 1.
3. Para corrigir uma parte do objeto ao longo da tomada, ative **Acompanhar seleção**. O sistema desloca cada traço pela diferença entre os centros da máscara de entrada. Ele não compensa rotação, deformação ou escala. Se o objeto sumir, use um traço fixo nesse intervalo. Para câmera em movimento ou grandes variações de forma, use trechos menores.
4. Alterne entre a tomada original, a sobreposição e a máscara para conferir o início e o fim da correção. **Desfazer** e **Refazer** operam na ordem dos traços. Cada geração admite até 80 traços, com até 512 pontos por traço.
5. Clique em **Gerar** para salvar outra máscara em CPU, sem executar o SAM ou o VACE. **Reabrir traços** recupera a entrada e as operações de uma geração para edição. **Usar como nova máscara** começa com o resultado renderizado e uma lista vazia de traços. Mantenha os arquivos de origem disponíveis para reabrir as operações.

O pincel gera uma máscara binária. Entradas com transparência gradual são convertidas com limiar 128. Os limites são conferidos no servidor. Se o navegador não abrir o H.264, a prévia usa quadros estáticos extraídos por FFmpeg.

### Verificação no conversível

Excluímos as duas rodas, o para-brisa e a faixa superior dos bancos com quatro traços que acompanham a máscara do SAM por 33 quadros. Aplicamos novamente −120° de matiz. Na região removida da seleção, a diferença absoluta média RGB em relação à tomada original caiu de 11,34 para 2,08 níveis em 255. A medida cobre apenas os pixels protegidos, com limiar de 128 no canal vermelho da máscara decodificada. Não é uma nota geral de qualidade. O modelo de movimento foi testado nesta cena de perfil.

Arquivos locais do teste incluem a [comparação](../outputs/matte/compare.mp4), a [tomada corrigida](../outputs/matte/protected.mp4), a [máscara](../outputs/matte/fixed.mp4) e os [traços normalizados](../outputs/matte/strokes.json). O portal numera quadros a partir de 1. O JSON começa em 0 e inclui os dois extremos do intervalo.

## Guiar uma edição com uma foto

Em **Editar objeto**, descreva a cena completa. Para usar uma foto do Elenco, escreva `@nome` ou clique na miniatura. A primeira menção inclui a descrição e as seguintes repetem apenas o nome. Para escrever um arroba literal, use `@@`. Se dois nomes trouxerem fotos, envie uma imagem em **Referência visual** para escolher a aparência desejada. O envio manual tem prioridade sobre as fotos do Elenco e mantém as descrições.

A referência deve ser uma imagem estática de até 24 megapixels. O Studio ajusta a orientação, preserva a proporção e preenche margens e transparência com cinza. O VACE recebe a imagem como guia. O fluxo remove os quadros latentes da referência antes de decodificar o vídeo. A foto pode influenciar a forma e a textura do objeto. Use a edição de matiz para mudanças de cor que precisam conservar a geometria.

**Reabrir edição** recupera os parâmetros, a seed do VACE e os arquivos disponíveis. Confira o Elenco antes de gerar novamente, pois os nomes são consultados a cada geração. O registro da edição salva a origem da referência e o SHA-256 dos pixels RGB preparados quando há uma imagem.

### Como conferir o resultado

- A revisão da máscara estima o deslocamento do fundo visível, do centro da seleção e da seleção em relação ao fundo, entre o primeiro e o último quadro. Cada par indica movimento horizontal e vertical em pixels. Pouca textura ou movimentos divergentes podem impedir a medição. Essa estimativa não reconstrói o movimento da câmera em 3D.
- Em **Comparar antes e depois**, confira o início, o meio e o fim. Uma tomada de dois quadros mostra duas linhas. A diferença absoluta média dos canais RGB é calculada separadamente dentro e fora da máscara, com limiar 128. A compressão pode mudar pixels mesmo nas áreas protegidas. As amostras não medem identidade nem descartam cintilação entre os quadros.

### Ensaio com e sem referência na T4

Usamos o mesmo conversível, máscara inicial do SAM, prompt, seed 4351, CFG 5 e 20 passos nas duas execuções do VACE 1.3B. A referência foi o primeiro quadro da versão azul com retoque de máscara em CPU. Só esse quadro foi enviado como imagem. A versão completa em CPU serviu como alvo de comparação alinhado à tomada. A máscara da composição foi binarizada em cinza a 128.

| VACE | Erro RGB dentro da seleção contra o alvo azul | Erro RGB fora contra a tomada original |
| --- | ---: | ---: |
| Apenas texto | 37,54 | 1,10 |
| Texto e foto | 22,65 | 1,10 |

A foto aproximou os pixels do alvo em 33 de 33 quadros, com queda de 39,7% na média interna. O resultado ainda muda o para-brisa, o interior e os detalhes das rodas. Para esta troca de pintura, a versão com matiz e máscara retocada preserva melhor as peças. A imagem de guia veio da própria tomada, condição favorável que não testa identidade entre cenas.

Confira a [comparação em quatro painéis](../outputs/identity/compare.mp4), o [quadro central](../outputs/identity/compare.jpg), a [folha a 30 fps](../outputs/identity/vace-30fps.jpg) e os [valores por quadro](../outputs/identity/metrics.json). A saída nativa tem 33 quadros em 832 × 480 a 16 fps. A folha repete quadros para amostrar a 30 fps. Os arquivos locais ficam fora do Git.
