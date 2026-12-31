# Typewriteer

A typewriter font that wears itself out. Each character has six versions, and rules inside the font pick one as the text is drawn, so "letter" never shows two identical t's. No JavaScript.

![Typewriteer sample](sample.png)

## Use it

```css
@font-face {
  font-family: Typewriteer;
  src: url(Typewriteer-Ink.woff2) format("woff2") tech(color-COLRv1),
       url(Typewriteer.woff2) format("woff2");
}
.typed {
  font-family: Typewriteer, monospace;
  font-variation-settings: "WEAR" 75, "LEVL" 10;
}
```

| Axis | Range | Default | What it does |
| --- | --- | --- | --- |
| `WEAR` | 0–100 | 75 | Chipped edges, worn spots and uneven, fading ink |
| `LEVL` | 0–100 | 10 | Letters sitting too high, too low or tilted |

In `fonts/`:

- `Typewriteer-Ink.woff2` fades the ink in whatever text colour you use. It needs COLRv1, which Chrome and Firefox support.
- `Typewriteer.woff2` has the same letters in solid ink, with stronger chipping to make up for it. Safari doesn't support COLRv1, so the CSS above gives it this one.
- `Typewriteer.ttf` is for desktop apps.

## Build

```sh
pip install brotli==1.2.1 fonttools==4.69.1 shapely==2.2.0
python build.py
```

The numbers that control the look are at the top of `build.py`.

## Good to know

- The wear looks random but isn't: the same line always prints the same way.
- Typing never changes earlier letters on the line. Editing mid-line changes a few of the letters after it, and rewrapping text changes some too.
- It covers basic Latin and Spanish. Other characters show a clean letter.
- It works in Chrome. An earlier version was checked in Safari, and the current one hasn't been yet. Firefox, Figma and Word are untested.

## Credits

Inspired by [Geist Mono Highlight](https://geist-mono-highlight.vercel.app), a font that highlights code with rules of its own. The letters start from [Courier Prime](https://github.com/quoteunquoteapps/CourierPrime).

## Licence

- The fonts, in `fonts/` and `sources/`: [SIL Open Font License 1.1](OFL.txt).
- The build script: [MIT](LICENSE).
