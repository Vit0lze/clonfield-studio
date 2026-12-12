# Auditoria de produção do ClonField

O ClonField organiza uma produção por tomadas. O trabalho começa na geração ou no material importado, passa por composição e revisão, e termina com uma montagem reproduzível e um pacote editável. O GPU executa os modelos. O acabamento, a montagem e a verificação de arquivos têm caminhos de CPU.

## Referências de produção

O [índice de inspeção](../outputs/auditoria-higgsfield/index.html) reúne 45 vídeos do canal, com 74.454 quadros em 849 folhas geradas no relógio de 30 fps. O índice mantém a taxa nativa e as medições de áudio de cada arquivo. Os casos Genjutsu, Editing Room e MCP 2.0 têm anotações por trecho no [painel de evidências](evidence/auditoria-higgsfield.canvas.tsx).

| Capacidade observada | Resultado verificável no ClonField | Critério em aberto |
| --- | --- | --- |
| Cenário composto com enquadramento em movimento | O Chroma aceita fundo estático ou em vídeo, máscara externa, regiões animadas e chaves de movimento no fundo. A [comparação em vídeo](../outputs/sequencia-original/movimento-em-chaves/fixo-e-chaveado.mp4) usa a mesma tomada com o fundo fixo e com chaves. | Rastrear câmera real, avaliar paralaxe e conferir bordas em cabelo, oclusões e desfoque. |
| Variação de personagem, objeto e cenário | O OpenJutsu compara o resultado e o intervalo original em uma régua comum antes de salvar uma nova versão. A receita preserva referências e seed efetiva. O Cinema converte o início do plano ao trocar tomadas com uma origem compartilhada e verifica se a imagem cobre o plano inteiro. | Confirmar a correspondência dos movimentos e a estabilidade de identidade em condições difíceis com geração real em GPU. |
| Montagem de vários planos, texto e áudio | O Cinema exporta vídeo, legendas, trilhas separadas, mix final em PCM e montagem em OpenTimelineIO. O [pacote editorial](../outputs/sequencia-original/sinal-distante-principal-editorial.zip) de 240 quadros foi extraído em outro diretório e relido com OpenTimelineIO 0.18.1. Um script de validação recriou no Blender VSE os três planos, a dissolvência de 12 quadros e as faixas de áudio. | Verificar a importação direta em editores compatíveis e comparar imagem a imagem a curva da dissolvência reproduzida pelo editor. |
| Continuidade do trabalho entre ferramentas | A importação e a publicação exigem conclusão persistida do job. Histórico, Fila e Ativos recuperam resultados e origens. O portal renova links de mídia quando necessário. | Verificar a sessão inteira em navegador, incluindo perda de rede durante reprodução e retomada depois de trocar a conexão. |

As peças de referência mostram o resultado publicado e as ferramentas que aparecem em tela. A contribuição exata de cada modelo e a avaliação perceptiva da faixa de áudio exigem evidência adicional. O filme de CPU demonstra o acabamento e a entrega do Studio.

O controle de continuidade percorreu os 66.480 quadros nativos dos 45 arquivos. Nos limiares padrão, marcou 26 trechos de pouca variação, três trechos escuros e uma oscilação de luminosidade. As folhas acima usam um relógio separado de 30 fps para facilitar a inspeção. O [índice de continuidade](../outputs/auditoria-higgsfield/continuidade/indice.csv) resume as medidas. Os JSONs na mesma pasta trazem os intervalos por clipe. O [script de evidência](evidence/higgsfield_continuity.py) permite reproduzir a medição a partir do inventário.

A verificação de continuidade foi comparada com as folhas de contato. No clipe `Dc_K8wyCza0`, o trecho de 61,23 a 64,23 s marcado como escuro e estático é uma cartela de encerramento. No clipe `DdCmWX3CE2U`, de 55,50 a 60,71 s, a análise marcou duas cartelas sucessivas. Os casos ajudam a interpretar os limites técnicos como pontos de inspeção na montagem. [Cartela escura](../outputs/auditoria-higgsfield/Dc_K8wyCza0/0021.jpg) · [Cartelas claras](../outputs/auditoria-higgsfield/DdCmWX3CE2U/0020.jpg)

Em `DcAD60KiRx5`, o aviso de oscilação entre 3,23 e 3,37 s coincide com a alternância de fundos claros e escuros na montagem do anúncio. [Quadros da oscilação](../outputs/auditoria-higgsfield/DcAD60KiRx5/0002.jpg)

Em **Sinal distante**, o limiar padrão de 0,003 marcou pouca variação de 0 a 3 s no plano com aproximação lenta. O FFmpeg encontrou 72 imagens decodificadas distintas nos primeiros 72 quadros. Com o limiar de 0,001, esses intervalos deixam de ser sinalizados. Os dois limiares podem ser usados na receita para revisar o efeito do ajuste em movimento sutil. [Controle da sequência original](../outputs/auditoria-higgsfield/continuidade/ClonField-sinal-distante.json)

## Correções desta rodada

| Área | Falha verificada | Comportamento após a correção |
| --- | --- | --- |
| Fluxos | Um ramo com condição falsa ainda resolvia vínculos. Nós malformados podiam quebrar a validação. O fan-out podia receber uma fonte ausente ou iterar uma string letra a letra. | O fluxo pula o ramo antes de resolver entradas, rejeita formas inválidas e executa um vínculo escalar uma vez. Uma lista vazia em tempo de execução gera um passo ignorado. |
| Fluxos | Reenquadramento e reescrita de texto, quando acionados pelo grafo, ignoravam valores padrão do catálogo. | A proporção vertical e o modelo de substituição simples funcionam quando os parâmetros são omitidos. |
| Cinema | A timeline editorial abria três trilhas sem o mix ouvido no filme. | A timeline conformada e a montagem com dissolvências usam o mesmo master PCM que alimenta o MP4. O remix abre as trilhas em outra timeline. |
| Cinema | Uma tomada mais curta em loop podia começar em outro ponto após a troca. Uma tomada com áudio mais curto podia silenciar o trecho usado. | A troca conserva a edição. Restaurar o início ou silenciar o original exige uma escolha explícita e entra no mesmo passo de desfazer. O cartão mostra a cobertura parcial do áudio e sinaliza mudança de proporção. |
| Cinema | Uma dissolvência podia ser recusada por causa de um som além do novo fim. A exportação podia encurtar ou omitir legendas sem indicar quais seriam afetadas. | Sons e legendas continuam nos tempos salvos, voltam se o filme ganhar duração e recebem avisos no editor. A régua mostra a duração do áudio decodificado que de fato cabe no filme. |
| Entrega | Um arquivo parcial de um job em execução ou cancelado podia virar entrada de outro app. | A API verifica publicação, origem e tamanho. Aceita o caminho legado para resultados publicados e expõe a cópia após gravá-la por inteiro. |
| Controle de vídeo | Uma sequência com forte alternância de luz podia passar pelos testes de congelamento e escuro sem sinalização. | A revisão lista oscilações de luminância média e lacunas na cadência, com navegação para cada ponto do arquivo. A última análise reabre em Fluxos na mesma conexão. |
| Geração Wan | FPS, passos e seed fracionários eram arredondados antes de validar. A seed de cada variação e a duração do arquivo entregue ficavam sem registro. | Cada tomada registra seed, hash do grafo, duração pedida, formato previsto e medidas do arquivo. É possível reabrir uma única variação. Divergências aparecem no portal e na receita do ativo publicado. |
| Geração LTX | A seed sorteada ficava somente no grafo enviado ao worker. | Cada variação registra seed, grafo, duração e formato. O portal reabre a variação escolhida com seus ajustes. |
| Quadros de referência | «Foto em movimento» e «Entre dois quadros» entregavam variações sem mostrar a proximidade dos extremos. A emenda do loop era descrita como garantida. | Cada tomada Wan compara o quadro decodificado com a referência enquadrada, mostra a diferença RGB média e, no loop, informa a medida da junção daquela variação. |
| Imagens | «Criar imagem» descartava a seed de cada variação. O refino usava outra seed inicial internamente. | A imagem final fica associada à sua seed inicial. A receita identifica a tentativa escolhida pelo refino, e reabrir a variação recupera a seed inicial e os controles salvos. |
| Edição de região | A máscara luminosa podia selecionar pixels totalmente transparentes. Regiões estreitas eram esticadas para caber na resolução do modelo. | A máscara combina luminosidade e opacidade. O editor prepara o recorte com margem sem alterar sua proporção e remove a margem antes de recompor a imagem. |
| Reenquadramento | Reenquadrar uma variação podia trocar a miniatura de outra. Reabrir o trabalho podia recortar de novo uma imagem já cortada. | A miniatura e a entrega pertencem ao resultado escolhido. O editor reencontra a versão original pelo job e mantém o download do resultado quando a origem fica indisponível. |
| Troca de rosto | Dois jobs podiam usar os mesmos diretórios de temporários e jobs do FaceFusion. | Cada execução recebe diretórios próprios, removidos ao terminar. |
| Áudio | A saída Opus virava arquivo genérico e a API recusava reenviá-la. | A saída tem tipo de áudio no player, no upload, no AssetRef e na mídia reutilizada. |
| Fábrica | Depois de uma falha em RIFE, um marcador antigo podia validar uma transição sem todos os quadros. | A geração invalida o marcador antes de substituir os arquivos e só registra a conclusão quando os 48 quadros esperados existem. |
| Exportação Cinema | Um erro do renderizador podia aparecer como cancelamento. | O job e o registro de exportação preservam o estado e a mensagem da falha. |
| Portal | A tela inicial descartava anexos em **Criar**. Histórico e Fila encaminhavam jobs de Cinema ou Fluxos para páginas inexistentes. | Imagens chegam como referências. Um anexo de vídeo abre as sugestões. Cinema, Fluxos e Biblioteca são destinos de acordo com o job. |
| Portal | Prefill e último job podiam atravessar conexões. Links expirados permaneciam em tela. | O estado fica associado à conexão. Histórico e Ativos renovam a mídia pela identidade do resultado ou da versão. |

## Componentes abertos e verificação

- **FFmpeg** executa composição, montagem, legendas e acabamento de áudio. **OpenTimelineIO** organiza a entrega editável. Os [recibos do Cinema](sources/V9-P1-CINEMA-001-recibos.md) e o [estudo de fontes](sources/research/V9-CINEMA-FONTES-ESTUDO.md) registram versões, licenças e limites da integração.
- **Blender** é a referência aberta para rastreamento e reconstrução de câmera. O estudo de fontes inclui fluxos de VFX com máscara e propagação temporal. Cada modelo e seus pesos exigem análise de licença e teste em hardware compatível antes de integrar.
- O reteste de entrega, fluxos e Chroma teve 56 testes aprovados com arquivos reais, FFmpeg e a API Starlette em processo. Início, Histórico, Fila, Ativos e a troca de conexão foram exercitados em Node com DOM simulado quando necessário. O executor de testes síncronos recebeu polling temporário fora do repositório porque o ambiente também bloqueia o despertar de um loop asyncio num exemplo mínimo independente do Studio.
- O reteste de Cinema e OpenTimelineIO teve 38 testes aprovados. No Blender 5.2.1, o teste do pacote movido confirmou 240 quadros a 24 fps, planos conformados de 72, 84 e 84 quadros e a dissolvência editável nos quadros 73 a 84. A faixa de mix e cada faixa separada começam no quadro 1 e duram 240 quadros.
- **Conferir continuidade** em Ativos ou Cinema analisa a versão escolhida. A oscilação é sinalizada após pelo menos quatro mudanças alternadas da luminância média, espaçadas por até 125 ms. O limiar padrão é 0,18 na escala digital normalizada. A lacuna exige pelo menos 250 ms e quatro vezes o intervalo mediano do vídeo. Esses dois sinais pedem revisão, pois efeitos intencionais podem produzi-los. Congelamento e escuro continuam decidindo o resultado técnico. [Filtros de vídeo do FFmpeg](https://ffmpeg.org/ffmpeg-filters.html#signalstats)
- Os testes que abrem um socket real do worker ficaram limitados pelo sandbox. A cadeia integral em GPU, o navegador real e a importação direta num editor compatível seguem em aberto. O teste inicial de interoperabilidade usou um script que traduz os tempos OTIO em elementos do Blender VSE.
- No Wan, o teste simulou o worker e gerou arquivos reais com FFmpeg. Para 1 s a 8 fps, o grafo pediu nove quadros, equivalentes a 1,125 s de apresentação. Uma segunda saída com oito quadros foi identificada como divergente. Reabrir a segunda variação recuperou a seed e recompôs o mesmo hash de grafo. O hash é calculado antes de o worker trocar os nomes das entradas. As mídias e versões usadas ficam na receita. [Implementação de vídeo do ComfyUI 0.44.0](https://github.com/Comfy-Org/ComfyUI/blob/v0.44.0/comfy_extras/nodes_video.py)
- O teste de quadros de referência usou uma entrada vertical recortada para um vídeo horizontal, duas versões com finais distintos e uma reinicialização do Studio. A prévia usa o recorte central e a amostragem bilinear dos nós Wan em imagens estáticas. A diferença RGB mede pixels e pode refletir compressão, tratamento de cor e mudança de enquadramento. Continuidade da atuação, identidade e qualidade artística precisam de revisão visual e de amostras geradas em GPU. [Nós Wan v0.44.0](https://github.com/Comfy-Org/ComfyUI/blob/v0.44.0/comfy_extras/nodes_wan.py), [rotina de recorte e escala](https://github.com/Comfy-Org/ComfyUI/blob/v0.44.0/comfy/utils.py)
- O lote de regressão desta rodada teve 118 aprovações, um teste pulado e 15 verificações externas excluídas. Em Node com DOM simulado, foram conferidos a revisão dos extremos, a reabertura de imagens e vídeos, o reenquadramento independente de duas variações e a recuperação da fonte original.

## Cobertura por etapa

| Etapa | Evidência atual | Próxima prova de qualidade |
| --- | --- | --- |
| Geração e refino de imagem | A API, o cálculo de tamanho, o preparo de LoRA, a seed e o refino têm testes de contrato. Folhas, enquadramento e composição local têm exercícios com arquivos reais. | Repetir a mesma direção em uma bateria de modelos da árvore atual. Avaliar identidade, composição, leitura de texto e perda de detalhe após ampliar. |
| Geração de vídeo e personagem | Wan e LTX verificam arquivos codificados em CPU com worker simulado. Há execuções históricas em GPU de Wan 5B, A14B Q4, filme por planos e uma folha de personagem. | Medir estabilidade ao longo do movimento, controle de câmera, correspondência com as imagens de referência, latência e pico de memória por modelo. [Validação histórica em GPU](VALIDACAO_GPU.md) |
| Composição, máscaras e 3D | Chroma, reenquadramento, máscaras e janela de execução do FaceFusion têm testes locais. Templates, MOSS e 3D passaram pela validação de grafos no ComfyUI em CPU em rodadas anteriores. | Testar movimento ocluso, cabelo, blur, mudanças de foco e paralaxe. Validar de fato as saídas 3D, MOSS, SeedVR2, OpenJutsu e FaceFusion em vídeo. [Testes com ComfyUI real](../tests/test_comfy_real.py) |
| Fábrica, áudio e Cinema | Os testes exercitam codecs, cache, cancelamento, montagem, legendas, sincronização e um pacote editorial renderizado. A Fábrica tem uma execução histórica com narração e legendas. | Medir sincronismo e inteligibilidade no filme completo, rever transições de ação e comparar o mix ouvido com o material aberto no editor de destino. [Validação histórica em GPU](VALIDACAO_GPU.md) |
| Portal, fila, ativos e fluxos | Testes em processo cobrem persistência, entrega, arcos de execução e reabertura. Interações críticas foram reproduzidas em DOM simulado. | Rodar a sessão inteira no navegador com conexão intermitente e ativos que mudam de versão durante a montagem. |

## Etapa 1 · Do quadro inicial à tomada em movimento

A primeira cena usa um conversível vermelho de perfil numa estrada costeira molhada. A cor facilita conferir o deslocamento em relação ao guard-rail. O pedido de câmera fixa permite separar movimento do carro e deslocamento do fundo. Os critérios visuais são preservar carroceria, rodas e reflexo, mover o veículo para a direita e manter a costa estável.

### Como repetir

Use um worker ComfyUI com o nó GGUF e os módulos do repositório. A execução original usou ComfyUI v0.44.0 numa Tesla T4 e reiniciou o worker entre as duas etapas para liberar memória. O script opera sobre o worker já disponível. Ele não aloca nem encerra sessões do Colab. Os dois primeiros comandos podem baixar modelos. O último é local e usa FFmpeg com drawtext.

```sh
python3 tests/gpu/coastal_take.py flux outputs/tomada-nova
python3 tests/gpu/coastal_take.py wan outputs/tomada-nova
python3 tests/gpu/coastal_take.py review outputs/tomada-nova
```

O script registra os prompts e a seed 4351. O FLUX.2 Klein 4B gera 768 × 448 em quatro passos. O Wan 2.2 TI2V 5B Q6_K usa a imagem como referência, com 20 passos e CFG 5. O pedido de 2 s a 16 fps resulta em 33 quadros por causa da restrição de comprimento do modelo. A duração codificada prevista é 2,0625 s. A [folha de contato](../outputs/t4-stage1/wan-30fps.jpg) usa 62 amostras a 30 fps com repetições. A medição usa os 33 quadros nativos.

### O que a revisão mede

- Nas entregas diretas de Wan e LTX, a revisão compara cada par consecutivo em 96 × 96, de 3 a 400 quadros. Desconta a mediana da mudança de luminância para reduzir o efeito de uma alteração global de exposição. Conta o par se pelo menos 0,5% dos pixels mudarem mais de 12 níveis em 255.
- Abaixo de 20% de pares ativos, o portal sinaliza pouca variação. A maior pausa aparente de pelo menos 0,25 s aparece com tempos aproximados pelo fps médio. O resultado continua disponível. O teste remoto de animação exige vídeo decodificável e pelo menos um par ativo.
- Um corte, um movimento de câmera ou ruído localizado podem elevar a contagem. Movimento sutil ou isolado pode passar despercebido. Avaliar direção, anatomia, identidade, textura e coerência física exige conferir os quadros.
- No controle feito com a mesma imagem congelada, 0 de 32 pares passaram o limiar e o detector de congelamento marcou 2,0625 s. A entrega passou nos requisitos de formato, duração e resolução.
- O controle de exposição marca diferenças absolutas de pelo menos 0,25 na luminância média normalizada de quadros vizinhos. O relatório armazena os índices a partir de zero. A interface conta quadros a partir de um. Um salto suspende o início automático na grade de resultados e dois reprovam o teste remoto da cena contínua. Um corte intencional também pode acionar o aviso. Essa heurística não certifica segurança fotossensível.

### Teste comparativo na T4

O quadro inicial preserva espaço na direção pedida e o reflexo no asfalto. O conversível aparece sem motorista, uma limitação de continuidade para a ação proposta. A revisão abaixo considera somente imagem e movimento. A cena não inclui áudio.

A primeira geração com UniPC levou 299,06 s, incluindo o preparo dos pesos. A diferença RGB média do quadro inicial foi de 1,52% da escala. Houve variação em 32/32 pares e nenhum congelamento ou trecho preto marcado pelo detector de continuidade. A folha revelou fortes distorções, desaparecimento do carro e seis saltos de brilho nos quadros nativos 3, 5, 12, 13, 27 e 28. **Tomada reprovada.** A fidelidade do primeiro quadro e a quantidade de movimento não garantem continuidade.

A segunda geração mudou apenas o sampler para Euler e levou 167,60 s com pesos em disco. O detector marcou quatro saltos, a carroceria permaneceu instável e as cores do cenário se romperam. **Tomada reprovada.** O tempo menor inclui a diferença de cache e não permite inferir vantagem de velocidade do sampler.

Para repetir as variações, copie o mesmo `flux.png` para duas pastas novas e substitua o estágio `wan` por `euler` ou `cfg`. Use `review` em cada pasta. Os tempos de geração foram medidos nos grafos executados no Colab. O script de reprodução foi consolidado depois das execuções. A revisão local foi exercitada nos arquivos baixados.

No portal, **Inspecionar quadros sem reproduzir** busca seis amostras ao longo do arquivo e os pares dos primeiros seis saltos de exposição. A busca do navegador é aproximada. Para avaliar a sequência, a folha de contato permite inspecionar cada amostra na régua de 30 fps. A barra do worker conserva o progresso atingido pelo sampler ao passar à decodificação.

Reduzir apenas o CFG de 5 para 2,5 com o sampler UniPC levou 168,79 s e deixou cinco saltos de brilho. **Tomada reprovada.** A próxima comparação usa o estágio `wide` com a receita inicial em 832 × 480 e a revisão `review-wide`.

### Resultado em 832 × 480

A [tomada em 832 × 480](../outputs/t4-stage1/wide/wan.mp4) levou 242,26 s com os pesos em disco. O maior uso de memória de GPU observado durante a amostragem foi de 13.107 MiB. A diferença RGB média inicial foi de 1,21%, com 32/32 pares ativos, zero saltos de brilho e nenhum trecho preto ou congelado detectado. A [folha de contato](../outputs/t4-stage1/wide/wan-30fps.jpg) preserva a silhueta e o cenário com muito mais estabilidade.

Nos quadros 1, 9, 17, 25 e 33, o centro horizontal dos pixels vermelhos ficou em 363, 382, 405, 432 e 450 px. A borda da falésia na linha 175 ficou em 401, 402, 403, 402 e 395 px. Usamos pixels abaixo da linha 198 com R > 90, R > 1,65 G e R > 1,5 B. Para localizar a falésia, buscamos o primeiro pixel da linha com média RGB abaixo de 105. O deslocamento relativo de cerca de 93 px sustenta o movimento para a direita. Ainda há deriva de fundo. O avanço é modesto para uma arrancada e a água projetada pelas rodas não ficou evidente.

**Aprovada como prévia de movimento.** O resultado justifica recomendar o tamanho padrão de 832 × 480 para essa cena. Uma única composição e uma seed não bastam para generalizar a todas as cenas. A [comparação local](../outputs/t4-stage1/index.html) inclui o controle congelado e as quatro versões. Os arquivos gerados ficam em outputs, fora do Git.

## Etapa 2 · Edição de um objeto

O [ensaio com a seleção do conversível](SELECAO_E_EDICAO_DE_OBJETOS.md) compara uma troca de cor em CPU e uma edição generativa com VACE 1.3B na mesma máscara do SAM 2.1. Os dois caminhos chegaram a uma saída em 832 × 480. A execução viabilizou edição localizada na T4. Ainda falta validar pessoas, oclusões, sequências longas e continuidade de identidade entre tomadas.

### Veredito de produção do conversível

**Reprovado como tomada final.** O carro avança sem um motorista visível, a arrancada tem pouco deslocamento relativo e a reação da pista molhada não convence. Esses problemas já aparecem na geração de origem. Comparar a estabilidade do brilho ou a quantidade de quadros diferentes não basta para aprovar uma ação.

O [ensaio de referência visual](SELECAO_E_EDICAO_DE_OBJETOS.md#ensaio-com-e-sem-referência-na-t4) melhorou a proximidade da cor, mas a edição generativa ainda redesenha peças. A próxima avaliação da geração de base deve verificar a presença do motorista desde o quadro inicial, rotação das rodas coerente com o avanço, contato com a pista, reflexos e resposta da água durante toda a aceleração. Avaliar o original antes de gastar GPU em edição, interpolação ou ampliação.

## Etapa 3 · Direção por plano e teste do motorista

Em **Fluxos → Storyboard em filme** ou **Planos prontos em filme**, escolha o formato e o modelo de vídeo. Um movimento em uma única linha vale para todos os planos. Para dirigir cada plano, escreva uma linha de movimento para cada imagem, na ordem da montagem. Linhas vazias são ignoradas. A prévia avisa quando as contagens divergem e impede o envio. No storyboard, descreva no primeiro campo o que precisa estar visível desde o início de cada plano, incluindo pessoas e objetos em contato.

Exemplo para três imagens de um conversível, em ordem de plano geral, detalhe da roda e perfil do motorista.

```text
Locked roadside camera. The car accelerates to the right, spray trailing behind both tires.
Track alongside the front wheel. The rim spins clockwise as water sprays backwards.
Hold the driver's profile in frame. His hands stay on the steering wheel as the coast moves past.
```

A montagem continua sem som. A animação usa 832 × 480 em paisagem e 480 × 832 na vertical. O vídeo quadrado usa 640 × 640 ou 608 × 608 se o número de quadros exceder o orçamento conservador de uma T4. A etapa de montagem ajusta o recorte para a proporção final. Confira as bordas de cada plano.

| Opção de animação | Pesos de vídeo sem cache | Ritmo | Passos |
| --- | ---: | ---: | ---: |
| Wan 5B Q6 | 12,4 GB | 24 fps | 20 |
| Wan A14B Q4 | 24,5 GB | 16 fps | 20 |
| Wan A14B Q4 com LightX2V | 26,9 GB | 16 fps | 4 |

Os tamanhos vêm do inventário de arquivos em `cf_wan.py`. A estimativa de download no portal desconta os arquivos presentes ao abrir a lista. A conferência de integridade ocorre na execução. A geração das imagens iniciais tem pesos separados. O A14B processa dois especialistas em sequência. Os testes dos grafos cobrem as três opções e os três formatos. A qualidade de cada combinação precisa ser conferida em vídeo.

### Como repetir o ensaio

Com o worker ComfyUI v0.44.0 e ComfyUI-GGUF instalados, execute a primeira etapa e escolha visualmente uma das três imagens. O script usa uma sessão já aberta. As etapas de geração podem baixar pesos. A revisão é local.

```sh
python3 tests/gpu/driver_take.py frames outputs/ensaio-motorista
python3 tests/gpu/driver_take.py fast outputs/ensaio-motorista --seed 4352
python3 tests/gpu/driver_take.py review outputs/ensaio-motorista/fast/4352
```

A opção `full` usa 20 passos sem os adaptadores rápidos e grava em outra pasta. A seed da imagem é escolhida no comando e a do vídeo é 4351. No ensaio desta rodada, a T4 recebeu os módulos de geração e executou os dois grafos separados com reinício do ComfyUI entre eles. A triagem e a revisão foram feitas localmente. A [imagem 4351](../outputs/driver/frame4351.png) cortou parte da roda traseira. A [4353](../outputs/driver/frame4353.png) cortou a traseira. Na [4352](../outputs/driver/frame4352.png), o motorista e as duas rodas estão visíveis e sobra pista à direita.

A revisão mede a posição da pintura vermelha abaixo da linha 198 com o mesmo critério do ensaio inicial. O centro dos pixels visíveis perde valor como medida de avanço quando parte do carro sai da tela. A folha a 30 fps repete quadros da entrega nativa de 16 fps. O enquadramento, a descrição e o modelo mudaram juntos em relação ao conversível anterior, portanto a comparação avalia o conjunto da produção.

### Resultado da T4 com LightX2V

A [nova tomada](../outputs/driver/wan.mp4) tem 33 quadros a 16 fps em 832 × 480, sem áudio. O processo de vídeo levou 461,3 s com os pesos em disco, incluindo reinícios e verificação. A [comparação sincronizada](../outputs/driver/compare.mp4) mostra a geração anterior acima e a nova abaixo. Também estão disponíveis a [folha a 30 fps](../outputs/driver/wan-30fps.jpg), [nove amostras nativas](../outputs/driver/samples.jpg) e a [medição por quadro](../outputs/driver/paint.json). Esses arquivos ficam no diretório local de resultados, fora do Git.

| Quadro nativo, contando desde 1 | 1 | 9 | 17 | 25 |
| --- | ---: | ---: | ---: | ---: |
| Centro da pintura no ensaio anterior, px | 363 | 382 | 405 | 432 |
| Centro da pintura com motorista, px | 304 | 317 | 403 | 602 |

No segundo ensaio, os avanços sucessivos em blocos de oito quadros foram de cerca de 13, 86 e 199 px. A partir do quadro 26 há pintura vermelha na borda direita. O centro deixa de representar o carro completo. A falésia permanece aproximadamente no mesmo lugar. Há um motorista visível e o reflexo acompanha a saída. A checagem marcou 30 de 32 pares ativos, sem salto de brilho, tela preta ou congelamento.

**Aprovado para estudar a arrancada. Pendente para entrega final.** O contorno do para-brisa muda na passagem da vista lateral para a traseira. O giro das rodas fica indistinto no desfoque e falta uma esteira de água convincente.

### Comparação com o perfil completo

Repetimos a tomada com a mesma imagem e seed. O A14B Q4 de 20 passos avançou mais no primeiro segundo, mas a câmera acompanhou o carro. Mantivemos o perfil rápido para estudar essa arrancada. A mudança simultânea dos adaptadores, passos, CFG e shift impede atribuir a diferença só à destilação. A [matriz de vídeo na T4](MATRIZ_VIDEO_T4.md) detalha os 15 ensaios, incluindo a correção da força da foto no LTX.
