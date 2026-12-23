TOPIC = "Why sunsets on Mars look blue"
CATEGORY = "Scientific discoveries"
SOURCES = [
    {
        "url": "https://www.jpl.nasa.gov/images/pia19400-sunset-in-mars-gale-crater/",
        "title": "Sunset in Mars’ Gale Crater",
        "publisher": "NASA / JPL-Caltech",
        "published": "2015-05-08",
        "excerpt": "Fine dust makes the blue near the Sun’s part of the sky much more prominent.",
    },
    {
        "url": "https://science.nasa.gov/solar-system/planets/mars/what-does-a-sunrise-sunset-look-like-on-mars/",
        "title": "What Do Sunrises and Sunsets Look Like on Mars?",
        "publisher": "NASA Science",
        "published": "2019-05-01",
        "excerpt": "A Martian sunset can appear blue near the Sun, with reddish dust coloring the rest of the sky.",
    },
]
SCRIPT = {
    "angle": "A visual comparison between familiar sunsets and a Martian observation",
    "hook_type": "Counterintuitive observation",
    "titles": [
        "Why sunsets on Mars look blue",
        "The blue glow around a Martian sunset",
        "What dust does to a sunset on Mars",
    ],
    "description": "Why a Martian sunset can glow blue. The observation and explanation come from NASA and JPL.",
    "hashtags": ["Mars", "SpaceScience", "Astronomy"],
    "claims": [
        {
            "text": "Curiosity photographed a blue glow close to the setting Sun on Mars.",
            "sources": [0, 1],
        },
        {
            "text": "Fine dust changes how different colors of light scatter in the Martian sky.",
            "sources": [0, 1],
        },
    ],
    "scenes": [
        {
            "label": "BLUE SUNSET ON MARS",
            "visual": "Real photograph of a Martian sunset: the small Sun low over the horizon near the Curiosity rover, with a pale blue glow around the Sun. Slow push in.",
            "shot_type": "photo",
            "shot_intent": "Focus attention on the blue glow around the low Sun in Curiosity’s photograph.",
            "search_query": "Mars sunset Curiosity rover",
            "narration": "Mars has blue sunsets. Curiosity caught that glow.",
        },
        {
            "label": "Fine dust fills the air",
            "visual": "Fine orange dust drifts through the Martian air and settles over the rocky ground, filling the sky with haze. Slow pull back.",
            "shot_type": "photo",
            "shot_intent": "Show a real Martian dust storm and the haze it creates.",
            "search_query": "Mars dust storm",
            "narration": "Tiny dust grains hang high across the thin Martian sky.",
        },
        {
            "label": "Red scatters wide",
            "visual": "Rocky red Martian terrain under a dusty sky photographed by a Mars rover. Slow pan left.",
            "shot_type": "photo",
            "shot_intent": "Show the dusty Martian landscape and red-tinted atmosphere.",
            "search_query": "Mars surface Curiosity",
            "narration": "Those fine particles scatter warm red and yellow sunlight all across the horizon.",
        },
        {
            "label": "Blue stays near the Sun",
            "visual": "Wide panorama of the Martian sky at sunset: blue light stays around the Sun while warmer red tones fill the rest of the sky. Slow pan right.",
            "shot_type": "photo",
            "shot_intent": "Show the blue light near the Sun against the wider, warmer sky.",
            "search_query": "Mars sunset sky",
            "narration": "Meanwhile blue light pushes forward, staying tightly concentrated around the setting Sun.",
        },
        {
            "label": "Earth flips the colors",
            "visual": "An Earth sunset over the sea horizon: warm orange light on the water and a low Sun touching the skyline. Slow pan right.",
            "shot_type": "video",
            "shot_intent": "Show moving water under the warm glow of an Earth sunset.",
            "search_query": "Earth sunset ocean horizon",
            "narration": "Here on Earth, dense air molecules scatter blue away first instead.",
        },
        {
            "label": "Same Sun. Different sky.",
            "visual": "Moving sunset clouds glowing over a bright horizon at dusk. Slow push in.",
            "shot_type": "video",
            "shot_intent": "Show dynamic sunset clouds lit by the low Sun.",
            "search_query": "Sunset sky clouds glowing",
            "narration": "It is the exact same Sun. Change the air around it and the sunset flips.",
        },
    ],
}
