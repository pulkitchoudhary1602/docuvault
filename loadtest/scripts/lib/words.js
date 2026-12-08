// Makes up documents and searches. The same numbers always give the same document.

const WORDS = `anchor apple arrow autumn bakery balloon bamboo barrel basket beacon bicycle blanket
blossom bottle bridge bucket butter cabin camera candle canyon carpet castle cedar cherry chimney
circle clover coast comet compass copper coral cotton cradle crystal curtain dairy desert diamond
dolphin dragon drawer eagle echo ember engine fabric falcon feather fern festival fiddle flame flute
forest fountain galaxy garden garlic ginger glacier globe granite gravel hammer harbor harvest hazel
helmet hollow honey horizon hunter island ivory jacket jasmine jungle kettle kitchen ladder lagoon
lantern lavender leather lemon library lighthouse linen lobster lumber magnet mango maple marble
market meadow melody mirror mitten monsoon mosaic mountain mustard needle nickel nutmeg oasis oat
ocean olive onyx orbit orchard oyster paddle palace paper parrot pasture pebble pencil pepper pigeon
pillow planet plaza pocket polar pond poppy porcelain prairie pumpkin puzzle quarry quartz quilt
rabbit raft rainbow raven ribbon river robin rocket saddle saffron sailor salmon sandal sapphire
scarf shadow shelter silver sketch sparrow spiral spruce stable statue summer sunset swallow tangle
teapot temple thicket thunder timber tower trumpet tulip tunnel turnip valley vanilla velvet violet
violin volcano walnut waterfall whistle willow window winter wizard yarn zephyr zinc`.split(/\s+/);

// Random numbers from 0 to 1 that only depend on the seed (the algorithm is called mulberry32)
function makeRandom(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const pick = (list, random) => list[Math.floor(random() * list.length)];

// Each document uses 60 of the words, so a search finds some documents but not all.
export function makeDocument(seed, wordCount) {
  const random = makeRandom(seed);
  const vocabulary = [];
  for (let i = 0; i < 60; i++) vocabulary.push(pick(WORDS, random));
  const sentences = [];
  for (let left = wordCount; left > 0; left -= 10) {
    const words = [];
    for (let i = 0; i < Math.min(10, left); i++) words.push(pick(vocabulary, random));
    sentences.push(`The ${words.join(' ')}.`);
  }
  return {
    name: `${vocabulary[0]}-${vocabulary[1]}-${seed}.txt`,
    text: sentences.join('\n'),
  };
}

// Few different ones, so most are in the cache
const REPEATED = ['lighthouse', 'river OR mountain', 'silver'];

export function repeatedQuery() {
  return pick(REPEATED, Math.random);
}

// So many different ones that hardly any is in the cache
export function variedQuery() {
  const a = pick(WORDS, Math.random);
  const b = pick(WORDS, Math.random);
  const c = pick(WORDS, Math.random);
  const kind = Math.random();
  if (kind < 0.4) return `${a} OR ${b} OR ${c}`;
  if (kind < 0.8) return `${a} ${b}`;
  return `${a.slice(0, 3)} ${b.slice(0, 4)}`; // the beginnings of words
}
