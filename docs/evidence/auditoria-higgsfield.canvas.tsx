import { Callout, Divider, Grid, H1, H2, H3, Link, Stack, Stat, Text } from "cursor/canvas";

export default function AuditoriaHiggsfield() {
  return (
    <Stack gap={18}>
      <H1>Higgsfield e ClonField</H1>
      <Text tone="secondary">Referências de produção, capacidades verificadas e lacunas de qualidade.</Text>
      <Grid columns={3} gap={12}>
        <Stat value="45" label="vídeos de referência locais" />
        <Stat value="849" label="folhas de contato a 30 fps" />
        <Stat value="74.454" label="quadros no relógio de inspeção" />
      </Grid>
      <Divider />
      <H2>O que aparece nas referências</H2>
      <H3>Genjutsu e produção híbrida · 41 s</H3>
      <Text>0–5 s mostram um suporte, um ventilador e chroma, seguidos de uma composição urbana. Em 7–16 s, a montagem compara atuação e cenário composto, incluindo um astronauta num ambiente lunar. Em 16–34 s, muda figurino, cenário, escala e ação em exemplos sucessivos. A montagem comercial reúne vários planos e tratamentos.</Text>
      <Text tone="secondary">Imagem a 24 fps na fonte · áudio −14,1 LUFS · pico real −2,1 dBTP.</Text>
      <H3>Editing Room · 59 s</H3>
      <Text>0–30 s alternam enquadramentos do apresentador em vertical. Entre 30 e 42 s aparecem cenário composto, material de referência e bastidores. O trecho final mostra versões de ambiente na interface. A cadência depende dos cortes e da progressão da demonstração.</Text>
      <Text tone="secondary">Imagem a 25 fps na fonte · áudio −14,2 LUFS · pico real +0,3 dBTP.</Text>
      <H3>MCP 2.0 · 85 s</H3>
      <Text>6–26 s vão de esboço a maquete e variantes de personagem. Em 30–40 s, a peça mostra um reel vertical com texto e timeline. Em 44–56 s, demonstra inserção do personagem em vídeo. Em 72–84 s, combina composição digital, outdoor e objetos físicos.</Text>
      <Text tone="secondary">Imagem a 24 fps na fonte · áudio −14,1 LUFS · pico real −2,1 dBTP.</Text>
      <Callout tone="neutral" title="Limite da evidência">
        As folhas documentam o que aparece na peça publicada. Os medidores caracterizam a faixa de áudio final. A contribuição de cada modelo, a qualidade perceptiva do som e a execução dos comandos exibidos exigem fontes separadas.
      </Callout>
      <Divider />
      <H2>O que o ClonField já oferece</H2>
      <Text weight="semibold">Chroma e composição</Text>
      <Text>Troca de fundo com vídeo ou imagem, máscara externa e interpolação de regiões por quadros-chave. A reconstrução 3D do movimento da câmera segue sem prova no Studio. O Blender tem um fluxo aberto de rastreamento e reconstrução de câmera.</Text>
      <Text><Link href="https://docs.blender.org/manual/en/latest/animation/constraints/motion_tracking/camera_solver.html">Documentação do Blender sobre câmera rastreada</Link></Text>
      <Text weight="semibold">Troca de personagem</Text>
      <Text>O grafo H3 integrado troca o sujeito principal e pede preservação do cenário e da atuação. O perfil documentado foi executado pelo upstream numa GPU de 96 GB. A execução local do modelo e a fidelidade em vários planos ainda precisam de comprovação.</Text>
      <Text><Link href="https://github.com/Comfy-Org/comfy-openjutsu/tree/70ec62df0eda7c58697ea3ac2050588513651583">Revisão do OpenJutsu integrada ao ClonField</Link></Text>
      <Text weight="semibold">Planejamento, montagem e som</Text>
      <Text>Storyboard, versões fixadas de tomadas, montagem Cinema, dissolvências, mix, legendas e saída OTIO cobrem etapas da produção. Os testes por CPU verificam partes da entrega. Ainda falta uma peça original completa com tomadas geradas no Studio, continuidade em sequência, avaliação de som por escuta e conferência no editor de destino.</Text>
    </Stack>
  );
}
