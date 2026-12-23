"""Build scene media queries and rank provider metadata against the same brief."""

import re
from dataclasses import dataclass

from app.config import CATEGORIES

STOP_WORDS = set(
    "a about after all also an and are as at be because been before between both but by can could did do does each few for from had has have he her here how i if in into is it its just like may more most no not of on one or other our out over said she so some than that the their them then there these those through to too under up us was we were what when where which while who why will with would you your new latest story video image photo footage clip show shows reveals explains demonstrates explores during across against".split()
)
GENERIC_VISUAL = set(
    "sunset sunsets sunrise sunrises sky skies blue red orange yellow glow glows "
    "light lights color colors colour colours horizon look looks".split()
)
GENERIC_FALLBACK = set(
    "nasa esa noaa usgs model models data view views close closeup shot "
    "scene realistic comparison image photo video".split()
)
SYNONYMS = {
    "mars": ("martian",),
    "moon": ("lunar",),
    "sun": ("solar",),
    "animal": ("wildlife", "animals", "fauna"),
    "mammal": ("mammals", "mammalian"),
    "jaguar": ("jaguars",),
    "car": ("automobile", "automobiles", "cars"),
    "brand": ("marque", "brands", "marques"),
    "business": ("commerce", "businesses"),
    "company": ("corporation", "firm", "companies", "corporations", "firms"),
    "economy": ("economic", "economics"),
    "luxury": ("upscale", "luxurious"),
    "market": ("marketplace", "markets", "marketplaces"),
    "archive": ("archival", "archives"),
    "archaeology": ("archeology", "archaeological", "archeological"),
    "artifact": ("relic", "artefact", "artifacts", "artefacts", "relics"),
    "civilization": ("civilisation", "civilizations", "civilisations"),
    "history": ("historical",),
    "excavation": ("excavations", "dig"),
    "behavior": ("behaviour", "behavioral", "behavioural"),
    "cognition": ("cognitive",),
    "memory": ("recall", "recollection", "memories", "recollections"),
    "perception": ("perceptual",),
    "psychology": ("psychological",),
    "invention": ("inventions", "innovation", "innovations"),
    "construction": ("building",),
    "robot": ("robots", "robotics"),
    "podcast": ("podcasts", "podcasting"),
    "interview": ("interviews",),
    "python": ("pythons",),
}
CANONICAL_TERMS = {
    alias: term for term, aliases in SYNONYMS.items() for alias in aliases
}


@dataclass(frozen=True)
class Sense:
    hint: str
    categories: tuple[str, ...]
    cues: str
    aliases: tuple[str, ...] = ()

    def matches(self, terms):
        return bool(terms & _concepts(self.cues))


AMBIGUOUS_SUBJECTS = {
    "jaguar": (
        Sense(
            "wildlife",
            ("Animal behavior",),
            "animal cat feline rainforest predator mammal panthera onca",
            ("onca",),
        ),
        Sense(
            "car",
            ("Business and luxury", "Engineering"),
            "car automotive vehicle sedan coupe convertible automaker carmaker brand",
        ),
    ),
    "python": (
        Sense(
            "snake",
            ("Animal behavior",),
            "animal snake snakes reptile reptiles serpent",
        ),
        Sense(
            "programming",
            ("Technology and AI",),
            "programming software code coding developer",
        ),
    ),
    "apple": (
        Sense("fruit", ("Animal behavior",), "fruit orchard apples fruiting"),
        Sense(
            "technology",
            ("Technology and AI", "Business and luxury"),
            "technology iphone mac macbook ipad software electronics company",
        ),
    ),
}


def _words(text):
    return list(
        dict.fromkeys(
            word
            for word in re.findall(r"[a-z0-9]+", text.casefold())
            if (
                len(word) >= 3
                or word in {"ai", "vr"}
                or (len(word) == 2 and word.isdigit())
            )
            and word not in STOP_WORDS
        )
    )


def _concept(word):
    return CANONICAL_TERMS.get(word, word)


def _concepts(text):
    return {_concept(word) for word in _words(text)}


def _resolve_sense(senses, category, authored, visual, context):
    # Explicit visual wording can override the genre. Narration can mention other senses.
    for terms in (authored, visual):
        matching = [sense for sense in senses if sense.matches(terms)]
        if len(matching) == 1:
            return matching[0]
    preferred = next((sense for sense in senses if category in sense.categories), None)
    if preferred:
        return preferred
    matching = [sense for sense in senses if sense.matches(context)]
    return matching[0] if len(matching) == 1 else None


class SceneMediaSearch:
    def __init__(self, scene, topic, category=None):
        authored = str(scene.get("search_query") or "")
        visual = f"{scene.get('visual') or ''} {scene.get('shot_intent') or ''}"
        description = visual + " " + str(scene.get("narration") or "")
        authored_words = _words(authored)
        seed = authored_words[:6] or _words(description)[:4]
        genre_words = _words(CATEGORIES.get(category, ""))
        context = _concepts(description + " " + (topic or ""))
        self.genre = {_concept(word) for word in genre_words}
        self.relevant = _concepts(authored + " " + description)
        subjects = _concepts(authored) - GENERIC_VISUAL - GENERIC_FALLBACK
        generic_genre_words = self.genre & _concepts(category or "")
        self.subjects = subjects - generic_genre_words or (_concepts(authored) - GENERIC_VISUAL)
        topic_words = [
            word
            for word in _words(topic or "")
            if word not in GENERIC_VISUAL and word not in GENERIC_FALLBACK
        ]
        self.anchors = topic_words[:2]
        self.senses = {}
        visual_words = _words(visual)
        visual_terms = {_concept(word) for word in visual_words}
        for subject in dict.fromkeys(
            map(_concept, authored_words or visual_words or seed)
        ):
            if subject in AMBIGUOUS_SUBJECTS:
                sense = _resolve_sense(
                    AMBIGUOUS_SUBJECTS[subject],
                    category,
                    subjects,
                    visual_terms,
                    context,
                )
                if sense:
                    self.senses[subject] = sense
        self.queries = self._queries(seed, topic, genre_words, context)

    def _queries(self, seed, topic, genre_words, context):
        queries = []

        def add(words):
            if not words:
                return
            parts = list(dict.fromkeys(words))
            concepts = {_concept(word) for word in words}
            parts.extend(subject for subject in self.senses if subject not in concepts)
            parts.extend(
                sense.hint
                for sense in self.senses.values()
                if _concept(sense.hint) not in concepts
            )
            query = " ".join(dict.fromkeys(parts))
            if query not in queries:
                queries.append(query)

        add(seed)
        seed_terms = {_concept(word) for word in seed}
        hints = [word for word in genre_words if _concept(word) not in seed_terms]
        if seed and hints:
            hint = next((word for word in hints if _concept(word) in context), hints[0])
            add([*seed[:3], hint])

        for index, word in enumerate(seed):
            if word in GENERIC_VISUAL or _concept(word) in self.senses:
                continue
            canonical = _concept(word)
            variants = (canonical, *SYNONYMS.get(canonical, ()))
            replacement = next(
                (variant for variant in variants if variant not in seed), None
            )
            if replacement:
                add([*seed[:index], replacement, *seed[index + 1 :]])
                break

        for limit in (4, 3, 2):
            candidate = list(seed[:limit])
            if self.anchors and not (
                {_concept(w) for w in candidate} & {_concept(a) for a in self.anchors}
            ):
                # Keep a core topic anchor so generic prefixes like "nasa model" don't drift off-subject.
                if all(w in GENERIC_FALLBACK or w in GENERIC_VISUAL for w in candidate):
                    candidate = [*candidate[:1], self.anchors[0]]
                else:
                    candidate.append(self.anchors[0])
            add(candidate)
        topic_words = _words(topic or "")[:3]
        if not seed or (
            not self.subjects or self.subjects & set(map(_concept, topic_words))
        ):
            add(topic_words)
        return queries[:5]

    def score(self, title, description="", *, stock=False):
        title_terms = _concepts(title)
        description_terms = _concepts(description)
        candidate = title_terms | description_terms
        for subject, sense in self.senses.items():
            aliases = set(sense.aliases)
            if not (subject in candidate or aliases & candidate) or not sense.matches(
                candidate
            ):
                return 0
            if not sense.matches(title_terms) and any(
                other.matches(title_terms)
                for other in AMBIGUOUS_SUBJECTS[subject]
                if other != sense
            ):
                return 0
            if aliases & title_terms:
                title_terms.add(subject)
            if aliases & description_terms:
                description_terms.add(subject)
        candidate = title_terms | description_terms
        if self.subjects and not self.subjects & candidate:
            return 0

        title_hits = len(self.relevant & title_terms)
        description_hits = len(self.relevant & description_terms)
        scene_hits = title_hits + description_hits
        if stock:
            scene_hits = len(self.relevant & candidate)
        elif not title_hits:
            return 0
        genre_hits = len((self.genre - self.relevant) & candidate)
        evidence = scene_hits + bool(genre_hits)
        # A resolved subject already has independent evidence of its intended sense.
        if not self.senses and evidence < (3 if stock else 2):
            return 0
        return (scene_hits if stock else 2 * title_hits + description_hits) * 3 + min(
            genre_hits, 2
        )
