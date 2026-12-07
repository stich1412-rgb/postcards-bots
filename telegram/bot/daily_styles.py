from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

MOSCOW_TIME = timezone(timedelta(hours=3))
ROTATING_THEMES = frozenset({"morning", "birthday", "anniversary", "night", "new_year"})
PER_GENERATION_THEMES = ROTATING_THEMES

THEME_SCENES = {'morning': ('a sunlit breakfast terrace above a calm lake, with porcelain coffee and wildflowers',
             'a bright Parisian-style cafe at opening time, with warm croissants and soft street bokeh',
             'a cozy linen bedroom flooded with sunrise, with a breakfast tray and airy curtains',
             'a flowering country garden at dawn, with dew, daisies, and a small tea table',
             'a modern high-rise kitchen at sunrise, with city reflections and fresh citrus',
             'a peaceful seaside veranda in the first golden light, with coffee and a light breeze',
             'an elegant greenhouse in the morning, with glass reflections, greenery, and white flowers',
             'a rustic wooden cottage porch, with a knitted throw, tea, honey, and sunbeams',
             'a clean Scandinavian breakfast interior, with pale wood, ceramics, and spring branches',
             'a lively Mediterranean balcony, with blue shutters, lemons, and a sparkling sea',
             'an autumn park cafe in crisp morning air, with amber leaves and a steaming cup',
             'a sun-filled citrus orchard breakfast pavilion, with orange blossom and fresh green leaves',
             'a vibrant flower-market terrace at dawn, with colorful bouquets arranged around a breakfast table',
             'a tropical waterfront breakfast deck, with hibiscus, turquoise water and sparkling morning '
             'reflections',
             'a charming painted country veranda with ripe berries, sunflowers and honey-colored sunlight',
             'a spring garden conservatory filled with tulips, lilac and luminous emerald foliage',
             'a cheerful seaside cafe with cobalt ceramics, bougainvillea and warm peach sunrise',
             'a mountain chalet balcony in clear morning light, with colorful alpine flowers and a breakfast tray',
             'a sunlit orchard picnic with poppies, red apples and patterned artisanal ceramics'),
 'birthday': ('an elegant candlelit dinner celebration with a couture cake and abundant fresh flowers',
              'a glamorous rooftop birthday party at golden hour with tasteful balloons and city lights',
              'a bright garden birthday brunch under flowering arches with gifts and a refined cake',
              'a cinematic black-and-gold evening celebration with champagne sparkle and soft bokeh',
              'a romantic blush-pink salon filled with peonies, ribbons, candles, and an artisan cake',
              'a modern editorial birthday studio with sculptural decorations and dramatic clean lines',
              'a warm family-style celebration in a beautiful country house with flowers and fairy lights',
              'a luxurious emerald ballroom with gold confetti, crystal lights, and an ornate cake',
              'a cheerful summer picnic celebration with wildflowers, fruit, ribbons, and gift boxes',
              'a sophisticated winter birthday setting with candles, velvet, frosted windows, and roses',
              'a festive Mediterranean terrace with bougainvillea, lanterns, cake, and sunset glow',
              'a joyful raspberry-and-gold celebration with layered flower arrangements, cake and satin ribbons',
              'a vibrant tropical garden party with coral hibiscus, turquoise accents and a tasteful birthday '
              'cake',
              'a bright cobalt and lemon-yellow courtyard birthday breakfast with flowers and wrapped gifts',
              'a magical violet evening birthday garden with luminous lanterns and jewel-colored blossoms',
              'an elegant emerald-and-ruby winter birthday reception with velvet, warm golden lights and flowers',
              'a rich tangerine and fuchsia summer celebration with citrus branches, colorful glass and a cake',
              'a sophisticated teal-and-copper birthday dinner with a floral centerpiece and candles',
              'a festive cherry-red and pearl art-deco birthday salon with satin ribbons and crystal lights'),
 'anniversary': ('a grand champagne reception with crystal glassware, red roses, and warm golden lights',
                 'an elegant theatre foyer celebration with velvet, chandeliers, and refined floral decor',
                 'a luxurious evening terrace overlooking the city, with champagne and luminous garlands',
                 'a stately ivory-and-gold banquet setting with orchids, candles, and a ceremonial cake',
                 'a sophisticated vineyard dinner at sunset with roses, glassware, and soft festoon lights',
                 'a dramatic art-deco celebration in black, gold, and pearl tones with geometric decor',
                 'a graceful garden gala beneath a floral canopy with sparkling drinks and elegant gifts',
                 'a premium modern restaurant scene with sculptural flowers and cinematic evening lighting',
                 'a classic ballroom celebration with deep burgundy velvet, crystal, and golden candlelight',
                 'an intimate lakeside jubilee dinner at dusk with lanterns and white floral arrangements',
                 'a festive winter conservatory with frosted glass, champagne, candles, and evergreen accents',
                 'a magnificent ruby-and-gold garden reception with abundant roses, crystal and warm festive '
                 'lights',
                 'a sapphire ballroom with gold floral installations, satin ribbons and a celebratory cake',
                 'an emerald and champagne conservatory gala with orchids and layered golden bokeh',
                 'a grand purple art-nouveau salon with irises, sculptural floral arrangements and polished brass',
                 'a festive terracotta villa courtyard with bougainvillea, citrus foliage and a rose-gold '
                 'reception table',
                 'a jewel-toned theatre terrace with rich red velvet, illuminated floral arches and champagne '
                 'sparkle',
                 'a luminous peony-filled garden celebration with raspberry flowers, jade leaves and elegant '
                 'gifts',
                 'a refined cobalt-and-white lakeside celebration with cornflowers, golden candles and crystal '
                 'reflections'),
 'night': ('a peaceful moonlit bedroom with linen bedding, a warm bedside lamp, and a starry window',
           'a dreamy balcony beneath a large moon, with lavender, candles, and a sleeping city below',
           'a cozy wooden cottage at night with a fireplace glow, soft blankets, and snowy windows',
           'a magical lakeside under stars, with moon reflections, fireflies, and delicate wildflowers',
           'an elegant blue-toned bedroom with sheer curtains, silver moonlight, and a sleeping cat',
           'a quiet seaside terrace at night with lanterns, gentle waves, and a deep indigo sky',
           'a fairytale garden gazebo with tiny lights, night flowers, and a luminous crescent moon',
           'a calm modern apartment above the night city, with tea, soft textiles, and distant lights',
           'a serene forest cabin under the Milky Way with warm windows and mist among the pines',
           'a romantic cloudlike dreamscape with subtle stars, pale flowers, and soft lunar glow',
           'an autumn reading nook at night with books, candles, a knitted blanket, and rain on glass',
           'a luminous sapphire garden terrace with warm lanterns, hydrangeas and a bright crescent moon',
           'a dreamy violet lakeside pavilion with reflected stars, glowing lanterns and night flowers',
           'a deep teal winter conservatory with a starry window, golden candles and rich evergreen branches',
           'a moonlit rose garden with plum-colored shadows, ruby flowers and delicate fireflies',
           'a cozy burgundy reading corner by a cobalt-blue night window, with a golden lamp and velvet textiles',
           'a tranquil midnight-blue seaside pergola with turquoise wave reflections and amber lanterns',
           'a magical indigo garden arch with wisteria, luminous constellations and warm fairy lights',
           'a rich emerald cabin interior against a violet snowy night, with copper candlelight and evergreen '
           'wreaths')}

VISUAL_LANGUAGES = ('lush editorial portrait photography with luminous saturated color, layered foreground flowers and richly '
 'detailed scenic depth',
 'cinematic celebration photography with jewel-toned color grading, radiant highlights and a clear photorealistic '
 'face',
 'romantic botanical photography with abundant detailed flowers, vivid petals and translucent backlit foliage',
 'premium advertising photography with bold harmonious colors, crisp materials and beautifully staged festive '
 'objects',
 'elegant magazine-cover portraiture with expressive color contrast, tactile fabrics and a richly styled '
 'environment',
 'magical storybook surroundings with a photorealistic person, luminous flowers and believable shimmering light',
 'polished fashion-campaign portraiture with striking color blocking, sculptural floral design and glowing depth',
 'fine-art portrait photography with painterly luminous light, rich pigments in the background and natural skin '
 'texture',
 'joyful commercial photography with sunlit saturated decor, fresh lively colors and a welcoming human expression',
 'dramatic jewel-toned portraiture with luminous shadows, vivid accent colors and a brightly readable face',
 'contemporary artistic poster photography with confident color contrasts, elegant graphic framing and expressive '
 'typography',
 'lush botanical portraiture with layered emerald foliage, vivid blossoms and sparkling atmospheric depth',
 'grand celebratory portraiture with opulent floral details, rich festive textiles and warm golden light',
 'art-nouveau floral poster composition with flowing botanical ornaments surrounding an unmistakably '
 'photorealistic face',
 'vintage travel-poster-inspired scenery in vivid coordinated colors, combined with a lifelike portrait and '
 'refined lettering',
 'ornamental watercolor flowers with rich transparent pigments surrounding a sharply recognizable photorealistic '
 'person',
 'decorative gouache-inspired background with bold velvety colors and a naturally photographed human face',
 'luminous stained-glass-inspired botanical background, jewel-like colored light and a natural unobstructed '
 'portrait',
 'fine layered paper-art floral scenery with vivid colored edges, realistic shadows and a photorealistic central '
 'person',
 'elegant silk-and-velvet styled photography with rich fabric color, detailed flowers and flattering portrait '
 'light',
 'modern floral still-life editorial style with ceramic textures, expressive saturated accents and a lifelike '
 'portrait',
 'vintage luxury greeting-card design with fresh rich colors, hand-crafted ornamental details and realistic '
 'portrait integration',
 'cinematic fairytale garden realism with luminous petals, layered glowing lights and saturated but harmonious '
 'scenery',
 'jewel-toned art-deco poster portrait with geometric ornamental accents, polished metallic highlights and '
 'legible elegant lettering',
 'lavish garden-party photography with vivid complementary flowers, glowing foliage and sparkling glass '
 'reflections',
 'dreamy photographic collage of flowers and luminous scenic layers, unified perspective and one realistic '
 'recognizable person')

PALETTES = ('sunflower yellow, clear sky blue, fresh leaf green and crisp white',
 'vibrant coral, turquoise, warm cream and luminous honey gold',
 'raspberry pink, apple green, pale warm ivory and bright golden sunlight',
 'apricot orange, rich teal, fresh mint and creamy white',
 'lemon yellow, cobalt blue, emerald foliage and warm pearl',
 'tulip red, spring green, bright ivory and gentle peach light',
 'lilac purple, sunny yellow, jade leaves and warm white',
 'tangerine, vivid azalea pink, tropical green and light cream',
 'cornflower blue, poppy red, golden wheat and fresh green',
 'watermelon pink, luminous aqua, crisp white and sunny gold',
 'peach gold, rich sea blue, bougainvillea magenta and green leaves',
 'strawberry red, pistachio green, honey gold and milk white',
 'orchid violet, apricot sunlight, emerald and luminous ivory',
 'bright marigold, peacock teal, berry red and warm porcelain',
 'vibrant rose pink, fresh lime green, clear blue and pale gold',
 'citrus orange, sapphire blue, glossy leaf green and warm white',
 'deep sapphire blue, luminous silver, rich violet and warm candle gold',
 'midnight indigo, emerald, moonlit pearl and amber lantern light',
 'royal purple, luminous turquoise, deep plum and small gold highlights',
 'cobalt night blue, vivid ruby flowers, cool silver and warm amber',
 'peacock teal, deep navy, amethyst and champagne-colored lights',
 'blue-black velvet, glowing cornflower blue, magenta blossoms and pale gold',
 'rich burgundy, midnight sapphire, copper lamp light and moonlit ivory',
 'deep emerald, violet-blue shadows, warm gold and luminous jade accents',
 'amethyst purple, royal blue, silver stars and tiny rose-gold highlights',
 'petrol blue, orchid violet, bright moon silver and glowing honey amber',
 'midnight navy, saturated fuchsia flowers, leaf emerald and golden fairy lights',
 'deep ultramarine, luminous turquoise reflections, aubergine and warm brass',
 'royal violet, cherry-red roses, midnight blue and a pearl crescent moon',
 'dark teal, cobalt, bright starlight silver and warm copper',
 'ink blue, luminous lavender, deep forest green and amber windows',
 'rich plum, deep sapphire, turquoise reflections and delicate gold sparks',
 'ruby red, royal gold, deep emerald and luminous ivory',
 'sapphire blue, champagne gold, pearl white and vibrant rose accents',
 'emerald velvet, antique gold, rich cream and scarlet roses',
 'royal purple, warm gold, jade foliage and luminous orchid pink',
 'raspberry, rose gold, ivory silk and dark emerald',
 'burgundy, polished brass, peacock teal and luminous cream',
 'cobalt blue, bright gold, ruby flowers and porcelain white',
 'coral red, deep turquoise, warm gold and pearl',
 'plum velvet, champagne highlights, saturated fuchsia and leaf green',
 'cherry red, gold foil, luminous ivory and sapphire accents',
 'rich teal, copper gold, apricot roses and creamy pearl',
 'violet, emerald, warm golden light and vivid magenta flowers',
 'marigold gold, royal blue, pearl and rich green foliage',
 'deep crimson, rose-gold satin, warm ivory and jade',
 'saturated pink peonies, sapphire shadows, gold and emerald leaves',
 'terracotta, vibrant bougainvillea, golden brass and deep teal',
 'raspberry pink, sunny gold, fresh green and luminous ivory',
 'turquoise, coral red, warm gold and creamy white',
 'cobalt blue, lemon yellow, cherry red and jade green',
 'royal violet, bright fuchsia, golden light and deep emerald',
 'ruby red, emerald velvet, gold and pearl',
 'tangerine, magenta, tropical green and warm cream',
 'peacock teal, copper, vivid peach flowers and ivory',
 'cherry red, polished gold, navy and pearl white',
 'orchid purple, radiant coral, glossy foliage and champagne',
 'sunflower gold, vivid sky blue, rose pink and fresh green',
 'sapphire, raspberry, luminous silver and emerald',
 'vibrant rose, warm apricot, gold and jade',
 'berry red, turquoise, honey gold and crisp white',
 'royal purple, ruby petals, warm ivory and pale gold',
 'emerald, vivid coral, champagne gold and bright pearl',
 'rich pink, cornflower blue, sunny yellow and fresh mint')

THEME_PALETTES = {'morning': ('sunflower yellow, clear sky blue, fresh leaf green and crisp white',
             'vibrant coral, turquoise, warm cream and luminous honey gold',
             'raspberry pink, apple green, pale warm ivory and bright golden sunlight',
             'apricot orange, rich teal, fresh mint and creamy white',
             'lemon yellow, cobalt blue, emerald foliage and warm pearl',
             'tulip red, spring green, bright ivory and gentle peach light',
             'lilac purple, sunny yellow, jade leaves and warm white',
             'tangerine, vivid azalea pink, tropical green and light cream',
             'cornflower blue, poppy red, golden wheat and fresh green',
             'watermelon pink, luminous aqua, crisp white and sunny gold',
             'peach gold, rich sea blue, bougainvillea magenta and green leaves',
             'strawberry red, pistachio green, honey gold and milk white',
             'orchid violet, apricot sunlight, emerald and luminous ivory',
             'bright marigold, peacock teal, berry red and warm porcelain',
             'vibrant rose pink, fresh lime green, clear blue and pale gold',
             'citrus orange, sapphire blue, glossy leaf green and warm white'),
 'night': ('deep sapphire blue, luminous silver, rich violet and warm candle gold',
           'midnight indigo, emerald, moonlit pearl and amber lantern light',
           'royal purple, luminous turquoise, deep plum and small gold highlights',
           'cobalt night blue, vivid ruby flowers, cool silver and warm amber',
           'peacock teal, deep navy, amethyst and champagne-colored lights',
           'blue-black velvet, glowing cornflower blue, magenta blossoms and pale gold',
           'rich burgundy, midnight sapphire, copper lamp light and moonlit ivory',
           'deep emerald, violet-blue shadows, warm gold and luminous jade accents',
           'amethyst purple, royal blue, silver stars and tiny rose-gold highlights',
           'petrol blue, orchid violet, bright moon silver and glowing honey amber',
           'midnight navy, saturated fuchsia flowers, leaf emerald and golden fairy lights',
           'deep ultramarine, luminous turquoise reflections, aubergine and warm brass',
           'royal violet, cherry-red roses, midnight blue and a pearl crescent moon',
           'dark teal, cobalt, bright starlight silver and warm copper',
           'ink blue, luminous lavender, deep forest green and amber windows',
           'rich plum, deep sapphire, turquoise reflections and delicate gold sparks'),
 'anniversary': ('ruby red, royal gold, deep emerald and luminous ivory',
                 'sapphire blue, champagne gold, pearl white and vibrant rose accents',
                 'emerald velvet, antique gold, rich cream and scarlet roses',
                 'royal purple, warm gold, jade foliage and luminous orchid pink',
                 'raspberry, rose gold, ivory silk and dark emerald',
                 'burgundy, polished brass, peacock teal and luminous cream',
                 'cobalt blue, bright gold, ruby flowers and porcelain white',
                 'coral red, deep turquoise, warm gold and pearl',
                 'plum velvet, champagne highlights, saturated fuchsia and leaf green',
                 'cherry red, gold foil, luminous ivory and sapphire accents',
                 'rich teal, copper gold, apricot roses and creamy pearl',
                 'violet, emerald, warm golden light and vivid magenta flowers',
                 'marigold gold, royal blue, pearl and rich green foliage',
                 'deep crimson, rose-gold satin, warm ivory and jade',
                 'saturated pink peonies, sapphire shadows, gold and emerald leaves',
                 'terracotta, vibrant bougainvillea, golden brass and deep teal'),
 'birthday': ('raspberry pink, sunny gold, fresh green and luminous ivory',
              'turquoise, coral red, warm gold and creamy white',
              'cobalt blue, lemon yellow, cherry red and jade green',
              'royal violet, bright fuchsia, golden light and deep emerald',
              'ruby red, emerald velvet, gold and pearl',
              'tangerine, magenta, tropical green and warm cream',
              'peacock teal, copper, vivid peach flowers and ivory',
              'cherry red, polished gold, navy and pearl white',
              'orchid purple, radiant coral, glossy foliage and champagne',
              'sunflower gold, vivid sky blue, rose pink and fresh green',
              'sapphire, raspberry, luminous silver and emerald',
              'vibrant rose, warm apricot, gold and jade',
              'berry red, turquoise, honey gold and crisp white',
              'royal purple, ruby petals, warm ivory and pale gold',
              'emerald, vivid coral, champagne gold and bright pearl',
              'rich pink, cornflower blue, sunny yellow and fresh mint')}

LIGHTING = ('soft golden sunrise',
 'diffused early-morning window light',
 'warm dawn backlight',
 'fresh bright morning light',
 'radiant early sunlight illuminating vivid petals with natural skin tones',
 'bright clear window light with golden edge light and colorful reflected highlights',
 'crisp morning sun with softly filled face shadows and glowing foliage',
 'luminous sunrise beams with warm peach highlights and fresh cool shadows',
 'fresh outdoor light with sparkling reflections and gentle portrait fill',
 'clear high-key morning lighting with strong clean color separation',
 'sunlit botanical backlight with rich green transparency and warm portrait fill',
 'warm celebratory candlelight',
 'flattering golden-hour light',
 'soft festive studio light',
 'sparkling evening lights',
 'luminous golden portrait light with vivid jewel-toned scenery and clean color contrast',
 'sparkling chandelier light with warm face fill and detailed rich shadows',
 'glowing sunset highlights with festive color reflections and realistic skin',
 'bright polished studio illumination with saturated decor and metallic sparkle',
 'soft flattering key light, luminous flowers and layered golden background bokeh',
 'radiant celebration lighting with crisp highlights on crystal, satin and colored petals',
 'rich cinematic color separation with warm face light and vivid background accents',
 'cool moonlight with warm lamp fill',
 'deep blue night ambience with gentle lantern light',
 'soft fireplace glow against dark windows',
 'subtle starlight and warm practical lights',
 'a deep blue night atmosphere with radiant amber lanterns and soft natural face fill',
 'rich violet-blue moonlight contrasted with warm golden candlelight',
 'luminous sapphire shadows, delicate silver highlights and flattering warm portrait light',
 'a dark indigo background with glowing emerald foliage and small gold lights',
 'silvery moonlight on flowers with a warm lamp gently illuminating the face',
 'deep teal night reflections with amethyst edge light and warm amber accents',
 'subtle starlight over saturated blue scenery, keeping the face clear and naturally lit',
 'soft golden reception light',
 'flattering evening candlelight',
 'bright diffused festive studio light',
 'cinematic warm chandelier light')

COMPOSITIONS = ('a waist-up portrait placed slightly off-center, with decorative depth and clear headline space above',
 'a close editorial portrait framed by foreground details, with generous clean negative space for type',
 'a three-quarter portrait with a diagonal visual flow from the subject toward the headline',
 'a centered formal portrait with symmetrical decor and a strong premium poster hierarchy',
 'a candid seated portrait using layered foreground, midground, and background storytelling',
 'a standing fashion portrait with a low horizon, confident posture, and spacious upper typography zone',
 'an intimate close-up with shallow depth of field and elegant type balanced beside the face',
 'a dynamic walking portrait with realistic movement and a clearly separated text area',
 'a relaxed table-side portrait with props guiding the eye toward the greeting',
 'a refined environmental portrait showing the full setting without reducing facial recognizability',
 'a gentle over-the-shoulder pose with the face turned to camera and glowing scene depth',
 'a classic seated studio pose refreshed by asymmetrical decor and modern editorial cropping',
 'a celebratory mid-shot with tasteful gesture, controlled confetti or petals, and uncluttered type space',
 'a quiet profile-to-three-quarter pose with a strong light path and balanced vertical layout',
 'a cinematic wide portrait cropped for a vertical card, with the person clearly dominant',
 'a softly posed portrait framed by an arch, window, or foliage to create natural visual focus',
 'a premium magazine-cover composition with disciplined spacing and no extra cover lines',
 'a natural eye-level portrait with authentic expression and richly layered background bokeh',
 'an elegant diagonal composition with foreground florals or objects kept away from the face',
 'a diagonal floral sweep framing a waist-up portrait, with a large uncluttered headline zone',
 'a graceful portrait surrounded by a partial botanical arch, with the headline in a clear contrasting panel',
 'an elegant portrait with layered colored scenery and a spacious lower-third greeting',
 'a close portrait balanced by a decorative floral corner and two beautifully spaced headline lines',
 'a refined asymmetrical portrait poster with a luminous headline area and rich scenic depth')

TYPOGRAPHY = ('large flowing copperplate-style Cyrillic calligraphy with elegant thick-and-thin strokes, restrained flourishes '
 'and generous spacing',
 'grand high-contrast Cyrillic display serif with graceful curved terminals and a polished gold-foil finish',
 'confident hand-painted Cyrillic brush lettering with smooth connected strokes and carefully open counters',
 'art-nouveau Cyrillic lettering with botanical curves, elongated verticals and subtle floral accents outside the '
 'letterforms',
 'festive engraved Cyrillic capitals with fine inner-line details and softly embossed metallic edges',
 'warm handwritten Cyrillic script with rounded shapes, natural rhythm and a clean contrasting outline',
 'vintage postcard Cyrillic display lettering with softly rounded serifs and colorful dimensional highlights',
 'elegant upright Cyrillic calligraphy with sweeping capitals and crisp readable lowercase forms',
 'bold contemporary Cyrillic poster serif with sculptural shapes and a subtle luminous drop shadow',
 'luxurious pearl-and-gold raised Cyrillic lettering with tactile depth, clean contours and minimal ornament',
 'refined italic Cyrillic serif with long graceful strokes, generous tracking and a thin decorative underline',
 'cheerful painted Cyrillic display letters with slightly rounded terminals and controlled two-tone highlights',
 'decorative art-deco Cyrillic lettering with geometric elegance, balanced widths and fine gold accents',
 'romantic pen-lettered Cyrillic script with delicate tapered strokes reinforced for clear small-screen reading',
 'satin-ribbon-inspired Cyrillic lettering with smooth broad strokes, believable folded highlights and highly '
 'legible shapes',
 'elegant illuminated Cyrillic lettering with restrained glowing edges and a sharp readable solid core',
 'hand-crafted calligraphic Cyrillic lettering with a softly embossed paper texture and tasteful floral framing',
 'classic celebratory Cyrillic serif with graceful swash capitals and vivid enamel-like color',
 'graceful modern Cyrillic script with spacious joins and a layered contrasting shadow',
 'ornamental engraved Cyrillic lettering in rich contrasting color with tiny metallic highlights',
 'luminous glass-like Cyrillic display lettering with smooth solid silhouettes and a crisp dark outline',
 'editorial Cyrillic serif with tall elegant capitals, soft metallic reflections and excellent line spacing',
 'vibrant retro Cyrillic lettering with gently curved baselines and controlled cream-and-jewel color contrast',
 'flowing luxury Cyrillic calligraphy with a clean raised-ink finish and only a few balanced flourishes')

THEME_WARDROBE = {'morning': ('a relaxed cream linen shirt',
             'a soft pastel knit cardigan',
             'an elegant light-blue cotton outfit',
             'a fresh floral day outfit',
             'a tailored ivory blazer',
             'a breezy coastal linen outfit',
             'a refined sage-green blouse',
             'a cozy textured sweater',
             'a minimalist sand-colored outfit',
             'a sunny yellow summer outfit',
             'a warm camel coat and soft scarf',
             'a pale mint spring outfit',
             'a crisp white shirt with soft blue layers',
             'a fresh coral linen outfit',
             'a vivid cornflower-blue casual outfit',
             'a sunflower-yellow light cardigan',
             'a jade-green blouse or shirt with natural fabric texture',
             'a raspberry-accented spring outfit'),
 'birthday': ('a sophisticated red evening outfit',
              'a champagne satin celebration outfit',
              'a pastel garden-party outfit',
              'a black formal evening outfit',
              'a romantic blush-colored outfit',
              'a modern sculptural party outfit',
              'an elegant family-celebration outfit',
              'an emerald velvet evening outfit',
              'a cheerful summer celebration outfit',
              'a refined winter velvet outfit',
              'a light Mediterranean festive outfit',
              'a polished sapphire party outfit',
              'a warm rose-gold celebration outfit',
              'a rich amethyst festive outfit',
              'a bright coral celebration outfit',
              'a peacock-teal satin-textured outfit',
              'a ruby-red outfit with tasteful gold details',
              'a sapphire-blue festive outfit'),
 'night': ('a soft ivory knit outfit',
           'a lavender silk lounge outfit',
           'a cozy wool cardigan',
           'a dark-blue relaxed evening outfit',
           'a pale-blue cotton night outfit',
           'a warm linen wrap',
           'a gentle floral night outfit',
           'a minimalist charcoal knit outfit',
           'a soft forest-green sweater',
           'a dreamy pearl-colored outfit',
           'a comfortable burgundy cardigan',
           'a silver-gray soft lounge outfit',
           'a deep teal evening knit outfit',
           'a deep sapphire soft lounge outfit',
           'a rich plum velvet-textured cardigan',
           'an elegant peacock-teal evening wrap',
           'a comfortable amethyst knit outfit',
           'a dark emerald relaxed outfit with subtle satin texture'),
 'anniversary': ('an elegant ivory evening outfit with refined accessories',
                 'a sophisticated deep emerald festive outfit',
                 'a polished burgundy celebration outfit',
                 'a tasteful navy formal outfit with subtle gold accents',
                 'a rich ruby celebration outfit with a refined silhouette',
                 'a royal-purple satin-textured festive outfit',
                 'a deep teal outfit with restrained copper details',
                 'a raspberry-colored celebration outfit',
                 'a cobalt formal outfit with pearl accents',
                 'an elegant emerald velvet-textured outfit',
                 'a rich burgundy outfit with fine gold details',
                 'a vibrant coral festive outfit',
                 'a sapphire evening outfit with a polished silhouette',
                 'a plum-colored formal outfit',
                 'a champagne-and-ruby celebration outfit',
                 'a sophisticated jade-green outfit',
                 'a warm copper and navy festive outfit',
                 'a cherry-red occasion outfit')}

THEME_SCENE_DETAILS = {'morning': ('a ceramic cup and delicate field flowers',
             'fresh pastries and a folded newspaper',
             'an airy curtain and a small breakfast tray',
             'dew-covered flowers and a teapot',
             'citrus fruit and clean glass reflections',
             'sea breeze and a single coffee cup',
             'green leaves and white blossoms',
             'a knitted throw and a jar of honey',
             'simple ceramics and budding branches',
             'lemon branches and blue shutters',
             'amber leaves and a steaming mug',
             'fresh berries and a linen napkin',
             'a glass vase and a small book',
             'layered fresh blossoms, satin ribbon details and luminous glass reflections',
             'ornamental botanical accents with rich color and fine material texture',
             'foreground flowers and softly glowing background lights',
             'detailed ceramics and lush greenery arranged with clear portrait space',
             'tasteful metallic details and richly colored decorative fabrics',
             'coordinated blooms and delicate points of reflected light'),
 'birthday': ('a single elegant cake and candles',
              'restrained balloons and city lights',
              'wrapped gifts beneath a flowering arch',
              'gold confetti and champagne sparkle',
              'peonies and delicate ribbons',
              'sculptural decorations and one gift box',
              'fairy lights and fresh flowers',
              'crystal highlights and an ornate cake',
              'picnic fruit and wildflower bouquets',
              'roses and warm candles',
              'bougainvillea and festive lanterns',
              'a delicate floral cake topper',
              'a few floating ribbons and glowing lights',
              'layered fresh blossoms, satin ribbon details and luminous glass reflections',
              'ornamental botanical accents with rich color and fine material texture',
              'foreground flowers and softly glowing background lights',
              'detailed ceramics and lush greenery arranged with clear portrait space',
              'tasteful metallic details and richly colored decorative fabrics',
              'coordinated blooms and delicate points of reflected light'),
 'night': ('a glowing bedside lamp and a starry window',
           'lavender and a quiet city skyline',
           'fireplace embers and snowy glass',
           'fireflies and moon reflections',
           'sheer curtains and a sleeping cat',
           'small lanterns and dark gentle waves',
           'tiny lights and night-blooming flowers',
           'a cup of tea and distant city lights',
           'misty pine trees and warm cabin windows',
           'subtle stars and pale flowers',
           'books, candlelight, and rain on glass',
           'a soft wool blanket and a crescent moon',
           'faint stars above a quiet garden',
           'layered fresh blossoms, satin ribbon details and luminous glass reflections',
           'ornamental botanical accents with rich color and fine material texture',
           'foreground flowers and softly glowing background lights',
           'detailed ceramics and lush greenery arranged with clear portrait space',
           'tasteful metallic details and richly colored decorative fabrics',
           'coordinated blooms and delicate points of reflected light'),
 'anniversary': ('crystal glassware and a graceful fresh rose arrangement',
                 'velvet textures, chandeliers, and restrained golden sparkle',
                 'an artisan celebration cake and beautiful floral arches',
                 'soft lanterns, champagne highlights, and festive ribbons',
                 'layered fresh blossoms, satin ribbon details and luminous glass reflections',
                 'ornamental botanical accents with rich color and fine material texture',
                 'foreground flowers and softly glowing background lights',
                 'detailed ceramics and lush greenery arranged with clear portrait space',
                 'tasteful metallic details and richly colored decorative fabrics',
                 'coordinated blooms and delicate points of reflected light')}

THEME_LIGHTING = {'morning': ('soft golden sunrise',
             'diffused early-morning window light',
             'warm dawn backlight',
             'fresh bright morning light',
             'radiant early sunlight illuminating vivid petals with natural skin tones',
             'bright clear window light with golden edge light and colorful reflected highlights',
             'crisp morning sun with softly filled face shadows and glowing foliage',
             'luminous sunrise beams with warm peach highlights and fresh cool shadows',
             'fresh outdoor light with sparkling reflections and gentle portrait fill',
             'clear high-key morning lighting with strong clean color separation',
             'sunlit botanical backlight with rich green transparency and warm portrait fill'),
 'birthday': ('warm celebratory candlelight',
              'flattering golden-hour light',
              'soft festive studio light',
              'sparkling evening lights',
              'luminous golden portrait light with vivid jewel-toned scenery and clean color contrast',
              'sparkling chandelier light with warm face fill and detailed rich shadows',
              'glowing sunset highlights with festive color reflections and realistic skin',
              'bright polished studio illumination with saturated decor and metallic sparkle',
              'soft flattering key light, luminous flowers and layered golden background bokeh',
              'radiant celebration lighting with crisp highlights on crystal, satin and colored petals',
              'rich cinematic color separation with warm face light and vivid background accents'),
 'night': ('cool moonlight with warm lamp fill',
           'deep blue night ambience with gentle lantern light',
           'soft fireplace glow against dark windows',
           'subtle starlight and warm practical lights',
           'a deep blue night atmosphere with radiant amber lanterns and soft natural face fill',
           'rich violet-blue moonlight contrasted with warm golden candlelight',
           'luminous sapphire shadows, delicate silver highlights and flattering warm portrait light',
           'a dark indigo background with glowing emerald foliage and small gold lights',
           'silvery moonlight on flowers with a warm lamp gently illuminating the face',
           'deep teal night reflections with amethyst edge light and warm amber accents',
           'subtle starlight over saturated blue scenery, keeping the face clear and naturally lit'),
 'anniversary': ('soft golden reception light',
                 'flattering evening candlelight',
                 'bright diffused festive studio light',
                 'cinematic warm chandelier light',
                 'luminous golden portrait light with vivid jewel-toned scenery and clean color contrast',
                 'sparkling chandelier light with warm face fill and detailed rich shadows',
                 'glowing sunset highlights with festive color reflections and realistic skin',
                 'bright polished studio illumination with saturated decor and metallic sparkle',
                 'soft flattering key light, luminous flowers and layered golden background bokeh',
                 'radiant celebration lighting with crisp highlights on crystal, satin and colored petals',
                 'rich cinematic color separation with warm face light and vivid background accents')}

THEME_COLOR_DIRECTION = {'morning': 'Fresh, joyful, sunlit morning energy. Make flowers, foliage and breakfast details colorful and '
            'inviting; use clean luminous color rather than beige-only minimalism. Keep the atmosphere clearly '
            'early-morning.',
 'night': 'A peaceful, clearly nighttime scene with deep saturated sapphire, indigo, violet or teal and delicate '
          'golden or silver glow. Preserve rich colored shadows and gentle face illumination; avoid turning night '
          'into daylight or making the entire card flat grey.',
 'anniversary': 'A generous elegant jubilee celebration with richly colored flowers, beautiful fabrics, crystal, '
                'ribbons and coordinated gold or jewel-tone accents. Make the scene festive and memorable, with '
                'decorative depth around a clearly recognizable person.',
 'birthday': 'Joyful, richly colored birthday styling with coordinated flowers, tasteful celebratory props and '
             'luminous accents. Make the setting exuberant and welcoming while keeping the portrait and greeting '
             'clean and prominent.'}

# ---- New Year postcard: the same rotating art direction as the other greeting themes.
THEME_SCENES['new_year'] = (
    'a cosy living room with a lavishly decorated fir tree, glowing garlands and wrapped gifts',
    'a snowy city square at blue hour with a tall illuminated fir tree and sparkling garlands',
    'a wooden chalet veranda among snow-covered pines, with lanterns and falling snow',
    'an elegant New Year dinner table with crystal glasses, tangerines, candles and fir branches',
    'a winter forest glade with a decorated fir tree, soft snowdrifts and warm fairy lights',
    'a festive ice rink at night under strings of lights, with a glowing fir tree in the background',
    'a grand hall with a towering fir tree, golden baubles and a sparkling chandelier',
    'a window seat overlooking a snowy evening street, with a garland-framed window and hot cocoa',
    'a night sky full of colourful fireworks above a snow-covered old town',
    'a fireplace corner with stockings, fir garlands, candles and a plate of ginger cookies',
    'a fairytale winter village with snowy roofs, glowing windows and a decorated fir tree',
    'a festive winter market with wooden stalls, lanterns, garlands and gently falling snow',
    'a snow-covered park alley lined with lit trees, with a red sleigh full of gifts',
    'a rooftop terrace above a glittering winter city at midnight, with sparklers and champagne',
    'a bright studio set with a white fir tree, silver and blue baubles and soft falling confetti',
    'a mountain valley at dusk with snowy peaks, a small lit cabin and a decorated fir tree',
    'a classic ballroom with a clock nearing midnight, serpentine streamers and golden lights',
    'a winter greenhouse with frosted glass, fir wreaths, red berries and warm lamp light',
    'a snowy riverside promenade with festive arches of light and a tall fir tree',
)
THEME_PALETTES['new_year'] = (
    'festive red, deep fir green, warm gold and snowy white',
    'icy blue, silver, crisp white and a touch of warm gold',
    'burgundy, champagne gold, cream and dark evergreen',
    'midnight blue, sparkling gold, pearl white and ruby red',
    'emerald green, cranberry red, copper and soft ivory',
    'frosty turquoise, lilac, silver and pure white',
    'warm amber, cinnamon, fir green and candlelight gold',
    'royal purple, antique gold, snow white and deep green',
    'scarlet, snow white, glossy black and bright gold',
    'powder pink, rose gold, cream and soft winter grey',
    'sapphire blue, crystal white, silver and warm lantern orange',
    'tangerine orange, fir green, cream and festive gold',
    'deep teal, bronze, ivory and berry red',
    'champagne, pearl, soft gold and gentle sky blue',
    'ruby red, emerald, sapphire and gold like glass baubles',
    'navy blue, frosted silver, white and glowing golden light',
)
THEME_WARDROBE['new_year'] = (
    'a cosy cream cable-knit sweater',
    'an elegant deep red evening outfit',
    'a festive emerald green velvet outfit',
    'a warm white knit sweater with a subtle Nordic pattern',
    'a smart navy outfit with a silver accent',
    'a champagne satin festive outfit',
    'a classic winter coat with a soft scarf',
    'a burgundy knit outfit with a golden brooch',
    'a snow-white festive outfit with delicate sparkle',
    'a stylish dark outfit with a subtle golden shimmer',
    'a soft grey wool sweater with a red scarf',
    'an elegant black velvet outfit with a festive detail',
    'a warm fir-green cardigan over a light top',
    'a silver-toned festive outfit',
    'a cosy beige turtleneck with a plaid scarf',
    'a festive sapphire blue outfit',
    'a light fur-trimmed winter outfit',
    'a classic red sweater with a white collar',
)
THEME_SCENE_DETAILS['new_year'] = (
    'glowing garlands and wrapped gifts with satin ribbons',
    'falling snowflakes and a sparkling fir tree',
    'tangerines, fir branches and golden baubles',
    'candles, crystal glasses and a bowl of sweets',
    'sparklers and soft bokeh lights',
    'a festive wreath with red berries and pine cones',
    'colourful fireworks and serpentine streamers',
    'a cup of hot cocoa and ginger cookies',
    'glass baubles, tinsel and warm fairy lights',
    'a snow-dusted lantern and fir garlands',
    'gift boxes, golden stars and confetti',
    'frosted window patterns and candlelight',
    'a red sleigh, snowdrifts and lit trees',
    'a clock showing almost midnight and champagne glasses',
    'silver snowflakes and blue baubles',
    'pine cones, cinnamon sticks and dried orange slices',
    'a garland-framed window and soft snow outside',
    'festive crackers, ribbons and a small fir tree',
    'strings of lights above a snowy street',
)
THEME_LIGHTING['new_year'] = (
    'warm glowing garland light with soft sparkling bokeh',
    'cool winter blue-hour light with warm golden accents',
    'cosy candlelight and fireplace glow',
    'bright festive studio light with gentle sparkle',
    'soft snowy daylight with warm fill on the face',
    'night-time fairy lights with colourful fireworks glow',
    'golden chandelier light with luminous highlights',
    'gentle lantern light in falling snow',
    'crisp frosty light with silver reflections',
    'warm window light against a blue winter evening',
    'sparkler glow with rich warm highlights',
)
THEME_COLOR_DIRECTION['new_year'] = (
    'A joyful, magical New Year celebration. Make the fir tree, garlands, baubles, snow and lights rich, '
    'colourful and luminous. Keep the scene clearly wintery and festive while the portrait and the '
    'greeting stay clean and prominent; avoid a dull grey or washed-out winter look.'
)


def moscow_date() -> date:
    return datetime.now(MOSCOW_TIME).date()


def _large_greeting_headline(theme: str) -> str:
    if theme == "birthday":
        return (
            " Birthday headline: always make the exact requested Russian greeting large, vivid, colorful and festive. "
            "Make its lettering approximately 2x the usual letter height and a main visual focal point. "
            "Reserve about 35-45% of the card height for the headline, with beautiful decorative Cyrillic lettering "
            "in rich harmonious colors coordinated with the selected palette and strong contrast for readability. "
            "Use one or two balanced lines; wrap a wide greeting instead of shrinking its letters. "
            "Keep all letters and flourishes inside safe margins, preserve the exact words and punctuation, "
            "and never cover the face or eyes. Recompose the portrait if needed while preserving likeness and natural proportions."
        )
    if theme not in {"morning", "anniversary", "night", "new_year"}:
        return ""
    return (
        " Headline scale and celebratory finish: use the same luxurious, decorative, "
        "high-impact greeting-card lettering treatment as a beautifully designed birthday card. "
        "Make the Russian greeting approximately 2x the usual lettering height, not simply a longer line. "
        "Reserve about 35-45% of the card height as a dedicated headline band, using one or two balanced lines. "
        "Make the words a main visual focal point, with bold elegant Cyrillic calligraphy or an expressive "
        "celebratory display serif, graceful swash capitals, clear thick-and-thin strokes and tactile raised-ink, "
        "enamel or gold-foil highlights coordinated with the selected palette. "
        "Keep the chosen lettering variation and adapt its ornament to this scene; do not use plain small captions. "
        "If the full greeting is too wide, wrap it over two lines instead of shrinking the letters. "
        "Recompose or modestly zoom out the portrait to leave room for the large title while preserving a "
        "recognizable face and natural proportions. Keep every letter and flourish fully inside safe margins; "
        "the title must never cover the face or eyes. Preserve the exact requested words and punctuation. "
        "For night cards retain deep nighttime colors and use luminous gold, pearl or silver lettering "
        "rather than turning the background into a daylight birthday scene."
    )


def daily_art_direction(
    theme: str, for_date: date | None = None, *, variation_index: int | None = None
) -> str:
    if theme not in ROTATING_THEMES:
        raise ValueError(f"Theme {theme!r} does not use daily art direction")
    if variation_index is not None and variation_index < 0:
        raise ValueError("variation_index must not be negative")
    expression = (
        " Facial expression: preserve each person's expression from the source photo, including the mouth shape "
        "and whether teeth are visible. Do not add a smile, grin, smiling eyes or exposed teeth if absent in the source. "
        "A neutral or serious face must stay neutral or serious; a source smile may be preserved without exaggeration. "
        "Festive mood and styling must not change the person's facial expression."
        if theme in {"birthday", "morning", "night", "new_year"}
        else ""
    )
    day = (for_date or moscow_date()).toordinal()
    index = variation_index if variation_index is not None else 0
    scene_index = day + index
    scene = THEME_SCENES[theme][scene_index % len(THEME_SCENES[theme])]
    wardrobe = THEME_WARDROBE[theme][scene_index % len(THEME_WARDROBE[theme])]
    details = THEME_SCENE_DETAILS[theme][scene_index % len(THEME_SCENE_DETAILS[theme])]
    visual = VISUAL_LANGUAGES[(day * 2 + 1 + index) % len(VISUAL_LANGUAGES)]
    palette = THEME_PALETTES[theme][(day * 3 + 2 + index) % len(THEME_PALETTES[theme])]
    light = THEME_LIGHTING[theme][(day * 5 + 3 + index) % len(THEME_LIGHTING[theme])]
    composition = COMPOSITIONS[(day * 7 + 4 + index) % len(COMPOSITIONS)]
    typography = TYPOGRAPHY[(day * 3 + 5 + index) % len(TYPOGRAPHY)]
    return (
        f"Scene: {scene}. Setting details: {details}. Wardrobe: {wardrobe}. "
        f"Visual language: {visual}. Color palette: {palette}. Lighting: {light}. "
        f"Composition: {composition}. Typography: {typography}. "
        f"Mood and color direction: {THEME_COLOR_DIRECTION[theme]} "
        "Color finish: use rich, vivid, harmonious colors, luminous depth and clear warm-cool contrast. "
        "Keep skin tones realistic and preserve detail in both highlights and colored shadows; "
        "avoid a washed-out, muddy, grey or uniformly beige result, harsh neon skin and flat desaturation. "
        "Build a complete polished greeting card with layered scenic depth, tactile materials and thoughtfully arranged decor. "
        "Preserve the recognizable face, apparent age, hairstyle and natural anatomy; adapt the clothing naturally. "
        "Keep flowers, ornaments and lettering away from the eyes, face and hands. "
        "Lettering design: draw the exact requested Russian headline as beautiful intentional Cyrillic typography, "
        "matching this card's chosen lettering style rather than using the same plain font on every card. "
        "Use large highly readable letterforms, correct spelling, intact characters, clean joins and comfortable line spacing. "
        "Place the headline in its own visually calm area with strong color or luminance contrast. "
        "Use a restrained outline, shadow or foil highlight when needed for readability; keep flourishes outside the letter bodies. "
        "Fit the entire headline inside generous margins, use at most two balanced lines when appropriate, "
        "and never crop letters, hide the face, add stray words or invent extra numbers."
        f"{_large_greeting_headline(theme)}"
        f"{expression}"
    )
