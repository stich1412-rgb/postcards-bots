from __future__ import annotations

from datetime import date, datetime, timedelta, timezone


MOSCOW_TIME = timezone(timedelta(hours=3))
ROTATING_THEMES = frozenset({"morning", "birthday", "anniversary", "night"})
PER_GENERATION_THEMES = frozenset({"morning", "birthday", "night"})


THEME_SCENES: dict[str, tuple[str, ...]] = {
    "morning": (
        "a sunlit breakfast terrace above a calm lake, with porcelain coffee and wildflowers",
        "a bright Parisian-style cafe at opening time, with warm croissants and soft street bokeh",
        "a cozy linen bedroom flooded with sunrise, with a breakfast tray and airy curtains",
        "a flowering country garden at dawn, with dew, daisies, and a small tea table",
        "a modern high-rise kitchen at sunrise, with city reflections and fresh citrus",
        "a peaceful seaside veranda in the first golden light, with coffee and a light breeze",
        "an elegant greenhouse in the morning, with glass reflections, greenery, and white flowers",
        "a rustic wooden cottage porch, with a knitted throw, tea, honey, and sunbeams",
        "a clean Scandinavian breakfast interior, with pale wood, ceramics, and spring branches",
        "a lively Mediterranean balcony, with blue shutters, lemons, and a sparkling sea",
        "an autumn park cafe in crisp morning air, with amber leaves and a steaming cup",
    ),
    "birthday": (
        "an elegant candlelit dinner celebration with a couture cake and abundant fresh flowers",
        "a glamorous rooftop birthday party at golden hour with tasteful balloons and city lights",
        "a bright garden birthday brunch under flowering arches with gifts and a refined cake",
        "a cinematic black-and-gold evening celebration with champagne sparkle and soft bokeh",
        "a romantic blush-pink salon filled with peonies, ribbons, candles, and an artisan cake",
        "a modern editorial birthday studio with sculptural decorations and dramatic clean lines",
        "a warm family-style celebration in a beautiful country house with flowers and fairy lights",
        "a luxurious emerald ballroom with gold confetti, crystal lights, and an ornate cake",
        "a cheerful summer picnic celebration with wildflowers, fruit, ribbons, and gift boxes",
        "a sophisticated winter birthday setting with candles, velvet, frosted windows, and roses",
        "a festive Mediterranean terrace with bougainvillea, lanterns, cake, and sunset glow",
    ),
    "anniversary": (
        "a grand champagne reception with crystal glassware, red roses, and warm golden lights",
        "an elegant theatre foyer celebration with velvet, chandeliers, and refined floral decor",
        "a luxurious evening terrace overlooking the city, with champagne and luminous garlands",
        "a stately ivory-and-gold banquet setting with orchids, candles, and a ceremonial cake",
        "a sophisticated vineyard dinner at sunset with roses, glassware, and soft festoon lights",
        "a dramatic art-deco celebration in black, gold, and pearl tones with geometric decor",
        "a graceful garden gala beneath a floral canopy with sparkling drinks and elegant gifts",
        "a premium modern restaurant scene with sculptural flowers and cinematic evening lighting",
        "a classic ballroom celebration with deep burgundy velvet, crystal, and golden candlelight",
        "an intimate lakeside jubilee dinner at dusk with lanterns and white floral arrangements",
        "a festive winter conservatory with frosted glass, champagne, candles, and evergreen accents",
    ),
    "night": (
        "a peaceful moonlit bedroom with linen bedding, a warm bedside lamp, and a starry window",
        "a dreamy balcony beneath a large moon, with lavender, candles, and a sleeping city below",
        "a cozy wooden cottage at night with a fireplace glow, soft blankets, and snowy windows",
        "a magical lakeside under stars, with moon reflections, fireflies, and delicate wildflowers",
        "an elegant blue-toned bedroom with sheer curtains, silver moonlight, and a sleeping cat",
        "a quiet seaside terrace at night with lanterns, gentle waves, and a deep indigo sky",
        "a fairytale garden gazebo with tiny lights, night flowers, and a luminous crescent moon",
        "a calm modern apartment above the night city, with tea, soft textiles, and distant lights",
        "a serene forest cabin under the Milky Way with warm windows and mist among the pines",
        "a romantic cloudlike dreamscape with subtle stars, pale flowers, and soft lunar glow",
        "an autumn reading nook at night with books, candles, a knitted blanket, and rain on glass",
    ),
}


VISUAL_LANGUAGES = (
    "high-end lifestyle photography with natural detail and restrained luxury",
    "cinematic editorial photography with rich depth and premium color grading",
    "airy romantic photography with delicate textures and graceful visual rhythm",
    "bold contemporary advertising photography with crisp detail and graphic clarity",
    "timeless magazine portraiture with elegant styling and softly rendered backgrounds",
    "warm storybook realism with believable materials and subtle magical atmosphere",
    "fashion campaign photography with polished styling and sophisticated art direction",
    "fine-art photographic realism with painterly light and nuanced tonal transitions",
    "bright commercial photography with joyful energy and immaculate production design",
    "moody luxury portraiture with deep tones, luminous highlights, and cinematic texture",
    "minimal modern photography with uncluttered forms and an expensive editorial finish",
    "lush botanical portraiture with layered natural details and realistic depth",
    "classic celebratory portraiture reimagined with a fresh contemporary finish",
)


PALETTES = (
    "apricot, cream, honey gold, and fresh green",
    "powder pink, champagne, pearl white, and rose gold",
    "deep emerald, warm gold, ivory, and black accents",
    "sky blue, lemon yellow, clean white, and soft coral",
    "burgundy, blush, antique gold, and candlelit amber",
    "lavender, misty blue, silver, and moonlit white",
    "terracotta, olive, sand, and sun-washed peach",
    "navy, sapphire, pale gold, and crystal highlights",
    "raspberry, cream, pistachio, and warm vanilla",
    "cocoa, caramel, linen, and muted copper",
    "aqua, turquoise, white, and sunrise peach",
    "plum, mauve, dusty rose, and soft bronze",
    "graphite, ivory, champagne, and one vivid jewel-tone accent",
)


LIGHTING = (
    "low golden sunlight with long soft shadows and gentle rim light",
    "large-window diffused daylight with luminous skin and natural reflections",
    "warm candlelight mixed with subtle ambient fill and sparkling highlights",
    "clean studio key light with soft sculpting and a controlled luminous background",
    "backlit sunrise haze with delicate flare and glowing atmospheric depth",
    "cinematic side light with rich contrast while keeping the face bright and flattering",
    "soft overcast daylight with silky tonal detail and realistic skin texture",
    "dappled light filtered through leaves, balanced by gentle portrait fill",
    "twilight blue-hour ambience with warm practical lights and refined color contrast",
    "moonlight-inspired cool illumination balanced by cozy warm foreground lights",
    "bright high-key light with soft shadows and an optimistic polished finish",
    "focused editorial light with luminous eyes, subtle edge light, and deep background bokeh",
    "gentle morning glow reflected from pale interiors for an airy natural look",
    "golden practical lights creating layered bokeh and a festive cinematic atmosphere",
    "dramatic chandelier light softened by flattering frontal fill",
    "quiet lamp light with velvety shadows and a calm intimate atmosphere",
    "sunlit reflections from water adding organic highlights and depth",
)


COMPOSITIONS = (
    "a waist-up portrait placed slightly off-center, with decorative depth and clear headline space above",
    "a close editorial portrait framed by foreground details, with generous clean negative space for type",
    "a three-quarter portrait with a diagonal visual flow from the subject toward the headline",
    "a centered formal portrait with symmetrical decor and a strong premium poster hierarchy",
    "a candid seated portrait using layered foreground, midground, and background storytelling",
    "a standing fashion portrait with a low horizon, confident posture, and spacious upper typography zone",
    "an intimate close-up with shallow depth of field and elegant type balanced beside the face",
    "a dynamic walking portrait with realistic movement and a clearly separated text area",
    "a relaxed table-side portrait with props guiding the eye toward the greeting",
    "a refined environmental portrait showing the full setting without reducing facial recognizability",
    "a gentle over-the-shoulder pose with the face turned to camera and glowing scene depth",
    "a classic seated studio pose refreshed by asymmetrical decor and modern editorial cropping",
    "a celebratory mid-shot with tasteful gesture, controlled confetti or petals, and uncluttered type space",
    "a quiet profile-to-three-quarter pose with a strong light path and balanced vertical layout",
    "a cinematic wide portrait cropped for a vertical card, with the person clearly dominant",
    "a softly posed portrait framed by an arch, window, or foliage to create natural visual focus",
    "a premium magazine-cover composition with disciplined spacing and no extra cover lines",
    "a natural eye-level portrait with authentic expression and richly layered background bokeh",
    "an elegant diagonal composition with foreground florals or objects kept away from the face",
)


TYPOGRAPHY = (
    "elegant hand-lettered calligraphy with restrained flourishes and excellent Cyrillic legibility",
    "bold modern display lettering with clean contours, subtle depth, and excellent Cyrillic legibility",
    "refined high-contrast serif lettering paired with one small calligraphic accent",
    "friendly hand-painted brush lettering, polished and highly legible rather than childish",
    "luxurious metallic serif typography with subtle embossing and realistic integration",
    "minimal contemporary sans-serif typography with generous spacing and premium hierarchy",
    "graceful vintage-inspired lettering, cleanly redrawn for perfect modern legibility",
    "soft dimensional lettering that echoes the palette without covering the person",
    "classic celebratory script with a fresh editorial layout and no excessive ornaments",
    "confident poster-style lettering balanced by one delicate handwritten flourish",
    "delicate illuminated lettering with restrained glow and crisp readable edges",
)


THEME_WARDROBE: dict[str, tuple[str, ...]] = {
    "morning": (
        "a relaxed cream linen shirt", "a soft pastel knit cardigan",
        "an elegant light-blue cotton outfit", "a fresh floral day outfit",
        "a tailored ivory blazer", "a breezy coastal linen outfit",
        "a refined sage-green blouse", "a cozy textured sweater",
        "a minimalist sand-colored outfit", "a sunny yellow summer outfit",
        "a warm camel coat and soft scarf", "a pale mint spring outfit",
        "a crisp white shirt with soft blue layers",
    ),
    "birthday": (
        "a sophisticated red evening outfit", "a champagne satin celebration outfit",
        "a pastel garden-party outfit", "a black formal evening outfit",
        "a romantic blush-colored outfit", "a modern sculptural party outfit",
        "an elegant family-celebration outfit", "an emerald velvet evening outfit",
        "a cheerful summer celebration outfit", "a refined winter velvet outfit",
        "a light Mediterranean festive outfit", "a polished sapphire party outfit",
        "a warm rose-gold celebration outfit",
    ),
    "night": (
        "a soft ivory knit outfit", "a lavender silk lounge outfit",
        "a cozy wool cardigan", "a dark-blue relaxed evening outfit",
        "a pale-blue cotton night outfit", "a warm linen wrap",
        "a gentle floral night outfit", "a minimalist charcoal knit outfit",
        "a soft forest-green sweater", "a dreamy pearl-colored outfit",
        "a comfortable burgundy cardigan", "a silver-gray soft lounge outfit",
        "a deep teal evening knit outfit",
    ),
}

THEME_SCENE_DETAILS: dict[str, tuple[str, ...]] = {
    "morning": (
        "a ceramic cup and delicate field flowers", "fresh pastries and a folded newspaper",
        "an airy curtain and a small breakfast tray", "dew-covered flowers and a teapot",
        "citrus fruit and clean glass reflections", "sea breeze and a single coffee cup",
        "green leaves and white blossoms", "a knitted throw and a jar of honey",
        "simple ceramics and budding branches", "lemon branches and blue shutters",
        "amber leaves and a steaming mug", "fresh berries and a linen napkin",
        "a glass vase and a small book",
    ),
    "birthday": (
        "a single elegant cake and candles", "restrained balloons and city lights",
        "wrapped gifts beneath a flowering arch", "gold confetti and champagne sparkle",
        "peonies and delicate ribbons", "sculptural decorations and one gift box",
        "fairy lights and fresh flowers", "crystal highlights and an ornate cake",
        "picnic fruit and wildflower bouquets", "roses and warm candles",
        "bougainvillea and festive lanterns", "a delicate floral cake topper",
        "a few floating ribbons and glowing lights",
    ),
    "night": (
        "a glowing bedside lamp and a starry window", "lavender and a quiet city skyline",
        "fireplace embers and snowy glass", "fireflies and moon reflections",
        "sheer curtains and a sleeping cat", "small lanterns and dark gentle waves",
        "tiny lights and night-blooming flowers", "a cup of tea and distant city lights",
        "misty pine trees and warm cabin windows", "subtle stars and pale flowers",
        "books, candlelight, and rain on glass", "a soft wool blanket and a crescent moon",
        "faint stars above a quiet garden",
    ),
}

THEME_LIGHTING: dict[str, tuple[str, ...]] = {
    "morning": (
        "soft golden sunrise", "diffused early-morning window light",
        "warm dawn backlight", "fresh bright morning light",
    ),
    "birthday": (
        "warm celebratory candlelight", "flattering golden-hour light",
        "soft festive studio light", "sparkling evening lights",
    ),
    "night": (
        "cool moonlight with warm lamp fill", "deep blue night ambience with gentle lantern light",
        "soft fireplace glow against dark windows", "subtle starlight and warm practical lights",
    ),
}


def moscow_date() -> date:
    return datetime.now(MOSCOW_TIME).date()


def daily_art_direction(
    theme: str, for_date: date | None = None, *, variation_index: int | None = None
) -> str:
    if theme not in ROTATING_THEMES:
        raise ValueError(f"Theme {theme!r} does not use daily art direction")

    selected_date = for_date or moscow_date()
    day = selected_date.toordinal()
    scenes = THEME_SCENES[theme]
    # Different strides make the combination repeat only after many years. Every
    # component changes on the next calendar day, so adjacent days never look alike.
    scene = scenes[day % len(scenes)]
    visual = VISUAL_LANGUAGES[(day * 2 + 1) % len(VISUAL_LANGUAGES)]
    palette = PALETTES[(day * 3 + 2) % len(PALETTES)]
    light = LIGHTING[(day * 5 + 3) % len(LIGHTING)]
    composition = COMPOSITIONS[(day * 7 + 4) % len(COMPOSITIONS)]
    typography = TYPOGRAPHY[(day * 3 + 5) % len(TYPOGRAPHY)]

    if theme in PER_GENERATION_THEMES and variation_index is not None:
        if variation_index < 0:
            raise ValueError("variation_index must not be negative")
        scene_index = day + variation_index
        scene = scenes[scene_index % len(scenes)]
        wardrobe = THEME_WARDROBE[theme][
            scene_index % len(THEME_WARDROBE[theme])
        ]
        setting_details = THEME_SCENE_DETAILS[theme][
            scene_index % len(THEME_SCENE_DETAILS[theme])
        ]
        visual = VISUAL_LANGUAGES[(day * 2 + 1 + variation_index) % len(VISUAL_LANGUAGES)]
        palette = PALETTES[(day * 3 + 2 + variation_index) % len(PALETTES)]
        light = THEME_LIGHTING[theme][
            (day * 5 + 3 + variation_index) % len(THEME_LIGHTING[theme])
        ]
        composition = COMPOSITIONS[
            (day * 7 + 4 + variation_index) % len(COMPOSITIONS)
        ]
        typography = TYPOGRAPHY[(day * 3 + 5 + variation_index) % len(TYPOGRAPHY)]
        return (
            f"Visual concept for {selected_date.isoformat()} Moscow time, "
            f"variation {variation_index + 1}. "
            f"Scene: {scene}. Setting details: {setting_details}. Wardrobe: {wardrobe}. "
            f"Visual language: {visual}. Color palette: {palette}. Lighting: {light}. "
            f"Composition: {composition}. Typography: {typography}. "
            "Follow this card's complete art direction rather than repeating a previous "
            "card. Adapt the wardrobe naturally to the person and preserve their "
            "recognizable face and features; keep decoration and lettering away from the face."
        )

    return (
        f"Daily visual concept for {selected_date.isoformat()} Moscow time. "
        f"Scene: {scene}. Visual language: {visual}. Color palette: {palette}. "
        f"Lighting: {light}. Composition: {composition}. Typography: {typography}. "
        "Treat this as today's complete art direction: follow every listed choice and do not fall "
        "back to a generic template from another day. Keep decorative objects away from the face."
    )
