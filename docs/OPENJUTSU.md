# OpenJutsu H3

Fonte integrada: [Comfy-Org/comfy-openjutsu](https://github.com/Comfy-Org/comfy-openjutsu/tree/70ec62df0eda7c58697ea3ac2050588513651583). O código, o grafo original, a licença MIT e os avisos de terceiros ficam em `vendor/openjutsu/`. O patch do node pack mantém a licença GPL-3.0.

No ClonField, o formulário usa o grafo local com clipe e imagem do personagem, início, duração, resolução, seed e primeiro quadro opcional fornecido por você. A coleta usa o mesmo histórico dos outros grafos. A rota local não chama o serviço de criação de quadro do upstream.

A duração pedida precisa caber no relógio da faixa de vídeo. A análise usa os timestamps dos quadros de imagem, mesmo quando a faixa de áudio se prolonga além deles.

Na revisão, o resultado controla as duas prévias. A régua percorre o intervalo comum com a atuação original. É possível abrir o restante do resultado pelo controle do próprio vídeo. A visão em cortina aparece quando as proporções são compatíveis. O alinhamento segue o tempo pedido na origem. A cadência dos quadros gerados pode variar.

Depois de conferir o vídeo, use **Salvar como nova tomada**. O resultado entra como versão no ativo do clipe de atuação. A receita aponta para as versões exatas da tomada, do personagem e do primeiro quadro, se fornecido. Ela registra a seed sorteada quando o formulário usa `-1`, a revisão do upstream e o hash do grafo preparado. Use **Reabrir troca de personagem** em Ativos para recuperar os ajustes e referências.

O resultado contém apenas o trecho selecionado. O cartão do Cinema mostra o intervalo pedido na tomada de origem. Em **Usar o tempo de referência**, o Cinema traduz a entrada do plano entre tomadas que compartilham a mesma origem. Uma entrada de 6 s vira 1 s em uma versão criada a partir de 5 s. O plano precisa caber inteiro no intervalo comum e a duração da montagem é preservada. Confira a atuação na prévia, porque o modelo pode mudar a cadência. Para um ajuste editorial independente, escolha **Manter o início local** ou **Começar a nova tomada em 0 s**.

O upstream executou esse perfil em RTX PRO 6000 de 96 GB. A T4 é bloqueada antes de preparar os pesos deste perfil. Para um worker compatível, leia os [requisitos e termos dos pesos](../vendor/openjutsu/build/model-files.md), aceite o acesso aos modelos aplicáveis no Hugging Face e ligue `PREPARE_OPENJUTSU` na célula do worker antes de iniciar o ComfyUI. A instalação usa o pack Akatz fixado, o patch upstream e as revisões de pesos documentadas. Se o worker já estiver ativo, pare-o antes de preparar o OpenJutsu.

O código Next.js original está disponível separadamente para quem já tem deployment e credenciais da Comfy Developer Platform. Seu uso pode consumir créditos da conta. O caminho local do ClonField usa ComfyUI em loopback.
