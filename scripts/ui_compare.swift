// ui_compare.swift: pixel comparison of an app screenshot with its Figma design frame (build step 7, decision 2026-12-05).
//
// Usage: /usr/bin/swift scripts/ui_compare.swift <request>
//        ui_compare-<hash> <request>           (the same source compiled with swiftc -O, cached by scripts/ui_compare.py)
// <request> is one JSON object, either inline (the argument starts with "{") or the absolute path of a JSON file:
//   {"design": "/abs/design.png", "app": "/abs/app.png", "out_dir": "/abs/out",
//    "crop": {"design": [top, bottom], "app": [top, bottom]},   fractions of each image's own height (status bar,
//                                                                home indicator), cut before anything else
//    "width_cap": 1170, "threshold": 0.1, "cell": 16, "hot_ratio": 0.04, "merge": 16, "max_regions": 12,
//    "pad": 16, "crop_max_side": 800}
// Steps: read both images with ImageIO (PNG or JPEG), scale each to the common width min(design, app, width_cap)
// keeping its aspect (high quality interpolation, drawn on white, converted to sRGB), cut the crop fractions, compare
// the top min(height) rows like pixelmatch v5 (YIQ delta, anti-aliasing detection), group differing pixels into
// regions on a grid of cells, and take the dominant colour of every region in both images.
// Writes into out_dir (which must exist): side-by-side.png (design | app | diff map, 16 px gaps, white), overlay.png
// (the design at 50% over the app), diff.png (the app in dimmed grey, differences red, anti-aliasing yellow) and
// prepped/r<N>-design.png, prepped/r<N>-app.png (each region padded, clipped, longer side at most crop_max_side).
// Prints one JSON object on stdout:
//   {"width", "height", "height_design", "height_app", "source": {"design": [w, h], "app": [w, h]},
//    "diff_pixels", "aa_pixels", "files": {...}, "regions": [{"box": [x, y, w, h], "diff_pixels",
//    "design_color": [r, g, b], "app_color": [r, g, b], "crops": {"design", "app"}}]}
// Boxes are pixels of the compared images, origin at the top left; file paths are relative to out_dir.
// An image that cannot be read, or an image too small after the crop, exits 1 with a message on stderr; a request
// that is not valid JSON exits 2. The diff only points at places: font anti-aliasing and live data give noise, and a
// model looks at the crops before anything is called a defect.
import CoreGraphics
import Foundation
import ImageIO

func fail(_ message: String, code: Int32 = 1) -> Never {
    FileHandle.standardError.write("ui_compare: \(message)\n".data(using: .utf8)!)
    exit(code)
}

let sRGB = CGColorSpace(name: CGColorSpace.sRGB)!
let bitmapInfo = CGImageAlphaInfo.premultipliedLast.rawValue  // RGBA in memory, 8 bits per channel

/// A top-down RGBA8 pixel buffer. Every image is drawn on opaque white, so all pixels are opaque and the
/// premultiplied values equal the straight ones.
final class Raster {
    let width: Int
    let height: Int
    let pixels: UnsafeMutablePointer<UInt8>

    init(width: Int, height: Int) {
        self.width = width
        self.height = height
        pixels = UnsafeMutablePointer<UInt8>.allocate(capacity: max(1, width * height * 4))
        pixels.initialize(repeating: 255, count: max(1, width * height * 4))
    }

    deinit { pixels.deallocate() }

    func context() -> CGContext {
        guard let context = CGContext(data: pixels, width: width, height: height, bitsPerComponent: 8,
                                      bytesPerRow: width * 4, space: sRGB, bitmapInfo: bitmapInfo) else {
            fail("cannot create a \(width)x\(height) drawing context")
        }
        context.interpolationQuality = .high
        return context
    }

    func image() -> CGImage {
        guard let image = context().makeImage() else { fail("cannot make an image of \(width)x\(height)") }
        return image
    }

    /// Copy `source` rows into this raster with its top left corner at (x, y); no clipping is needed by callers.
    func blit(_ source: Raster, x: Int, y: Int, rows: Int? = nil) {
        let count = min(rows ?? source.height, source.height, height - y)
        for row in 0..<max(0, count) {
            (pixels + ((y + row) * width + x) * 4).update(from: source.pixels + row * source.width * 4,
                                                          count: source.width * 4)
        }
    }

    func crop(x: Int, y: Int, width w: Int, height h: Int) -> Raster {
        let out = Raster(width: w, height: h)
        for row in 0..<h {
            (out.pixels + row * w * 4).update(from: pixels + ((y + row) * width + x) * 4, count: w * 4)
        }
        return out
    }

    /// A copy scaled down so the longer side is at most `maxSide` (never enlarged).
    func shrunk(maxSide: Int) -> Raster {
        let longer = max(width, height)
        if longer <= maxSide { return self }
        let scale = Double(maxSide) / Double(longer)
        let out = Raster(width: max(1, Int((Double(width) * scale).rounded())),
                         height: max(1, Int((Double(height) * scale).rounded())))
        out.context().draw(image(), in: CGRect(x: 0, y: 0, width: out.width, height: out.height))
        return out
    }
}

func readImage(_ path: String) -> CGImage {
    guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          CGImageSourceGetCount(source) > 0,
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        fail("cannot read image \(path)")
    }
    return image
}

func writePNG(_ raster: Raster, _ path: String) {
    guard let target = CGImageDestinationCreateWithURL(URL(fileURLWithPath: path) as CFURL, "public.png" as CFString,
                                                       1, nil) else {
        fail("cannot create \(path)")
    }
    CGImageDestinationAddImage(target, raster.image(), nil)
    if !CGImageDestinationFinalize(target) { fail("cannot write \(path)") }
}

/// The image scaled to `width` with its aspect kept, then cut by the crop fractions of its scaled height (a fraction
/// is scale invariant; rounding at the common scale gives images of the same aspect the same cut).
func prepare(_ image: CGImage, width: Int, top: Double, bottom: Double, label: String) -> Raster {
    let fullHeight = max(1, Int((Double(image.height) * Double(width) / Double(image.width)).rounded()))
    let cutTop = Int((Double(fullHeight) * top).rounded())
    let cutBottom = Int((Double(fullHeight) * bottom).rounded())
    let height = fullHeight - cutTop - cutBottom
    if height < 1 { fail("the \(label) image is too small after the crop (\(image.width)x\(image.height))") }
    let out = Raster(width: width, height: height)
    // CoreGraphics has its origin at the bottom left: the cut bottom rows lie below the context.
    out.context().draw(image, in: CGRect(x: 0, y: -cutBottom, width: width, height: fullHeight))
    return out
}

// --- locating a partial frame (build step 7 demo) ------------------------------------------------------------------
// A frame exported from Figma is often part of a screen (a card, a sheet, a component) while the app shot is the whole
// screen, or the frame is a whole scrolling page and the shot one viewport. Top-aligned rows then compare different
// things (the demo's frame was the summary card, so every region was noise). The smaller image is located in the other
// by zero-mean normalized cross-correlation of luminance on a grid about 160 px wide, refined at full size around the
// best place, and only that window is compared. The score (-1..1) goes into the result: a low one means the frame is
// probably not on this screen.

let partialAspect = 0.85  // a height/width ratio below 85% of the other image's makes the image a part of it

func scaledRaster(_ raster: Raster, factor: Double) -> Raster {
    let out = Raster(width: max(1, Int((Double(raster.width) * factor).rounded())),
                     height: max(1, Int((Double(raster.height) * factor).rounded())))
    out.context().draw(raster.image(), in: CGRect(x: 0, y: 0, width: out.width, height: out.height))
    return out
}

func luma(_ raster: Raster) -> [Double] {
    var out = [Double](repeating: 0, count: raster.width * raster.height)
    for i in 0..<(raster.width * raster.height) {
        let p = raster.pixels + i * 4
        out[i] = 0.299 * Double(p[0]) + 0.587 * Double(p[1]) + 0.114 * Double(p[2])
    }
    return out
}

/// Zero-mean normalized cross-correlation of `w` x `h` pixels of `needle` (row length `nw`) from its row `ny` with the
/// window of `hay` (row length `hw`) at (x, y), every `step`-th pixel.
func ncc(_ needle: [Double], _ nw: Int, _ ny: Int, _ hay: [Double], _ hw: Int, _ x: Int, _ y: Int, _ w: Int, _ h: Int,
         step: Int = 1) -> Double {
    var sa = 0.0, saa = 0.0, sb = 0.0, sbb = 0.0, sab = 0.0, count = 0.0
    var row = 0
    while row < h {
        var col = 0
        let n0 = (ny + row) * nw, h0 = (y + row) * hw + x
        while col < w {
            let a = hay[h0 + col], b = needle[n0 + col]
            sa += a; saa += a * a; sb += b; sbb += b * b; sab += a * b; count += 1
            col += step
        }
        row += step
    }
    let va = saa - sa * sa / count, vb = sbb - sb * sb / count
    if va <= 1e-6 || vb <= 1e-6 { return 0 }
    return (sab - sa * sb / count) / (va * vb).squareRoot()
}

/// Horizontal bands of a needle `h` rows high: about a sixth of its width each, at least three.
func bands(width: Int, height: Int) -> [(y: Int, h: Int)] {
    let count = max(3, min(24, Int((Double(height) / max(1.0, Double(width) / 6.0)).rounded())))
    let size = max(1, height / count)
    return (0..<count).map { i in (y: i * size, h: i == count - 1 ? height - i * size : size) }.filter { $0.h > 0 }
}

/// The needle's score at (x, y): the mean correlation of the better half of its bands, so a part of the frame that
/// differs from the app (a footer, a tab bar, other data) does not pull the place away from the parts that match. A band
/// outside the hay (the needle may hang over its top or bottom edge) scores 0.
func bandScore(_ needle: [Double], _ nw: Int, _ hay: [Double], _ hw: Int, _ hh: Int, _ x: Int, _ y: Int, _ w: Int,
               _ parts: [(y: Int, h: Int)], step: Int) -> Double {
    var scores = parts.map { part -> Double in
        let top = y + part.y
        return top < 0 || top + part.h > hh ? 0 : ncc(needle, nw, part.y, hay, hw, x, top, w, part.h, step: step)
    }
    scores.sort(by: >)
    let keep = max(1, (scores.count + 1) / 2)
    return scores.prefix(keep).reduce(0, +) / Double(keep)
}

let minOverlap = 0.6  // at least 60% of the needle's height lies on the hay (the frame may reach past the shot)

/// Where `needle` lies on `hay` (both at the same scale, the needle not wider): the top left corner (y may be negative or
/// leave the needle's bottom below the hay) and the score.
func locate(_ needle: Raster, in hay: Raster, grid: Int = 160) -> (x: Int, y: Int, score: Double) {
    let factor = min(1.0, Double(grid) / Double(hay.width))
    let small = (needle: scaledRaster(needle, factor: factor), hay: scaledRaster(hay, factor: factor))
    let sw = min(small.needle.width, small.hay.width), sh = small.needle.height
    let sn = luma(small.needle), shay = luma(small.hay)
    let smallParts = bands(width: sw, height: sh)
    let smallIn = min(small.hay.height, Int((Double(sh) * minOverlap).rounded(.up)))
    var best = (x: 0, y: 0, score: -2.0)
    for y in (smallIn - sh)...(small.hay.height - smallIn) {
        for x in 0...(small.hay.width - sw) {
            let score = bandScore(sn, small.needle.width, shay, small.hay.width, small.hay.height, x, y, sw, smallParts,
                                  step: 1)
            if score > best.score { best = (x, y, score) }
        }
    }
    let full = (needle: luma(needle), hay: luma(hay))
    let radius = Int((1.0 / factor).rounded(.up)) + 1
    let fullIn = min(hay.height, Int((Double(needle.height) * minOverlap).rounded(.up)))
    let minY = fullIn - needle.height, maxY = hay.height - fullIn, maxX = max(0, hay.width - needle.width)
    let cx = Int((Double(best.x) / factor).rounded()), cy = Int((Double(best.y) / factor).rounded())
    var refined = (x: min(max(0, cx), maxX), y: min(max(minY, cy), maxY), score: -2.0)
    let step = max(1, needle.width / 400)
    let parts = bands(width: needle.width, height: needle.height)
    let y0 = min(max(minY, cy - radius), maxY), x0 = min(max(0, cx - radius), maxX)
    for y in y0...max(y0, min(maxY, cy + radius)) {
        for x in x0...max(x0, min(maxX, cx + radius)) {
            let score = bandScore(full.needle, needle.width, full.hay, hay.width, hay.height, x, y, needle.width, parts,
                                  step: step)
            if score > refined.score { refined = (x, y, score) }
        }
    }
    return refined
}

/// The overlapping part of a placed needle and its hay, both cut to the same size: the needle's part, the hay's part,
/// the box on the hay and the needle's rows and columns outside the hay ([top, bottom], [left, right], needle pixels).
func overlap(_ needle: Raster, _ hay: Raster, _ place: (x: Int, y: Int, score: Double))
    -> (needle: Raster, hay: Raster, box: [Int], rows: [Int], cols: [Int]) {
    let top = min(max(0, place.y), hay.height - 1), bottom = max(top + 1, min(hay.height, place.y + needle.height))
    let left = min(max(0, place.x), hay.width - 1), right = max(left + 1, min(hay.width, place.x + needle.width))
    let needleTop = min(max(0, top - place.y), needle.height - 1), needleLeft = min(max(0, left - place.x), needle.width - 1)
    let rows = min(bottom - top, needle.height - needleTop), cols = min(right - left, needle.width - needleLeft)
    return (needle.crop(x: needleLeft, y: needleTop, width: cols, height: rows),
            hay.crop(x: left, y: top, width: cols, height: rows),
            [left, top, cols, rows], [needleTop, needle.height - needleTop - rows],
            [needleLeft, needle.width - needleLeft - cols])
}

// --- pixelmatch v5 (mapbox/pixelmatch, ISC licence), ported -------------------------------------------------------

@inline(__always) func rgb2y(_ r: Double, _ g: Double, _ b: Double) -> Double {
    r * 0.29889531 + g * 0.58662247 + b * 0.11448223
}

@inline(__always) func rgb2i(_ r: Double, _ g: Double, _ b: Double) -> Double {
    r * 0.59597799 - g * 0.27417610 - b * 0.32180189
}

@inline(__always) func rgb2q(_ r: Double, _ g: Double, _ b: Double) -> Double {
    r * 0.21147017 - g * 0.52261711 + b * 0.31114694
}

@inline(__always) func blend(_ c: Double, _ a: Double) -> Double { 255 + (c - 255) * a }

/// Squared YIQ distance between pixel k of img1 and pixel m of img2, negative when img2 is darker; with yOnly the
/// brightness difference only. Semi-transparent colours are blended with white (a no-op here: rasters are opaque).
@inline(__always) func colorDelta(_ img1: UnsafeMutablePointer<UInt8>, _ img2: UnsafeMutablePointer<UInt8>,
                                  _ k: Int, _ m: Int, _ yOnly: Bool) -> Double {
    let ri1 = img1[k], gi1 = img1[k + 1], bi1 = img1[k + 2], ai1 = img1[k + 3]
    let ri2 = img2[m], gi2 = img2[m + 1], bi2 = img2[m + 2], ai2 = img2[m + 3]
    if ai1 == ai2 && ri1 == ri2 && gi1 == gi2 && bi1 == bi2 { return 0 }
    var r1 = Double(ri1), g1 = Double(gi1), b1 = Double(bi1)
    var r2 = Double(ri2), g2 = Double(gi2), b2 = Double(bi2)
    if ai1 < 255 {
        let a = Double(ai1) / 255
        r1 = blend(r1, a); g1 = blend(g1, a); b1 = blend(b1, a)
    }
    if ai2 < 255 {
        let a = Double(ai2) / 255
        r2 = blend(r2, a); g2 = blend(g2, a); b2 = blend(b2, a)
    }
    let y1 = rgb2y(r1, g1, b1)
    let y2 = rgb2y(r2, g2, b2)
    let y = y1 - y2
    if yOnly { return y }
    let i = rgb2i(r1, g1, b1) - rgb2i(r2, g2, b2)
    let q = rgb2q(r1, g1, b1) - rgb2q(r2, g2, b2)
    let delta = 0.5053 * y * y + 0.299 * i * i + 0.1957 * q * q
    return y1 > y2 ? -delta : delta
}

/// True when the pixel has 3+ adjacent pixels of exactly the same colour.
@inline(__always) func hasManySiblings(_ img: UnsafeMutablePointer<UInt8>, _ x1: Int, _ y1: Int,
                                       _ width: Int, _ height: Int) -> Bool {
    let x0 = max(x1 - 1, 0), y0 = max(y1 - 1, 0)
    let x2 = min(x1 + 1, width - 1), y2 = min(y1 + 1, height - 1)
    let pos = (y1 * width + x1) * 4
    var zeroes = (x1 == x0 || x1 == x2 || y1 == y0 || y1 == y2) ? 1 : 0
    for x in x0...x2 {
        for y in y0...y2 {
            if x == x1 && y == y1 { continue }
            let pos2 = (y * width + x) * 4
            if img[pos] == img[pos2] && img[pos + 1] == img[pos2 + 1] && img[pos + 2] == img[pos2 + 2]
                && img[pos + 3] == img[pos2 + 3] {
                zeroes += 1
            }
            if zeroes > 2 { return true }
        }
    }
    return false
}

/// True when the pixel is likely anti-aliasing ("Anti-aliased Pixel and Intensity Slope Detector", V. Vysniauskas
/// 2009, as pixelmatch implements it).
func antialiased(_ img: UnsafeMutablePointer<UInt8>, _ x1: Int, _ y1: Int, _ width: Int, _ height: Int,
                 _ img2: UnsafeMutablePointer<UInt8>) -> Bool {
    let x0 = max(x1 - 1, 0), y0 = max(y1 - 1, 0)
    let x2 = min(x1 + 1, width - 1), y2 = min(y1 + 1, height - 1)
    let pos = (y1 * width + x1) * 4
    var zeroes = (x1 == x0 || x1 == x2 || y1 == y0 || y1 == y2) ? 1 : 0
    var minDelta = 0.0, maxDelta = 0.0
    var minX = 0, minY = 0, maxX = 0, maxY = 0
    for x in x0...x2 {
        for y in y0...y2 {
            if x == x1 && y == y1 { continue }
            let delta = colorDelta(img, img, pos, (y * width + x) * 4, true)
            if delta == 0 {
                zeroes += 1
                if zeroes > 2 { return false }
            } else if delta < minDelta {
                minDelta = delta; minX = x; minY = y
            } else if delta > maxDelta {
                maxDelta = delta; maxX = x; maxY = y
            }
        }
    }
    if minDelta == 0 || maxDelta == 0 { return false }
    return (hasManySiblings(img, minX, minY, width, height) && hasManySiblings(img2, minX, minY, width, height))
        || (hasManySiblings(img, maxX, maxY, width, height) && hasManySiblings(img2, maxX, maxY, width, height))
}

/// pixelmatch over the top `height` rows of both rasters (same width). Returns the mask (0 same, 1 different,
/// 2 anti-aliasing), the counts, and the diff map drawn on the second image like pixelmatch's output.
func pixelmatch(_ one: Raster, _ two: Raster, height: Int, threshold: Double)
    -> (mask: [UInt8], diff: Int, aa: Int, map: Raster) {
    let width = one.width
    let img1 = one.pixels, img2 = two.pixels
    let map = Raster(width: width, height: height)
    let out = map.pixels
    var mask = [UInt8](repeating: 0, count: width * height)
    let alpha = 0.1  // pixelmatch's default opacity of the grey background
    func drawGray(_ pos: Int) {
        let value = blend(rgb2y(Double(img2[pos]), Double(img2[pos + 1]), Double(img2[pos + 2])),
                          alpha * Double(img2[pos + 3]) / 255)
        let byte = UInt8(max(0, min(255, value)))
        out[pos] = byte; out[pos + 1] = byte; out[pos + 2] = byte; out[pos + 3] = 255
    }
    func draw(_ pos: Int, _ r: UInt8, _ g: UInt8, _ b: UInt8) {
        out[pos] = r; out[pos + 1] = g; out[pos + 2] = b; out[pos + 3] = 255
    }
    if memcmp(img1, img2, width * height * 4) == 0 {  // identical: the fast path
        for i in 0..<(width * height) { drawGray(i * 4) }
        return (mask, 0, 0, map)
    }
    let maxDelta = 35215 * threshold * threshold  // 35215 is the largest possible YIQ distance
    var diff = 0, aa = 0
    mask.withUnsafeMutableBufferPointer { flags in
        for y in 0..<height {
            for x in 0..<width {
                let pos = (y * width + x) * 4
                let delta = colorDelta(img1, img2, pos, pos, false)
                if abs(delta) > maxDelta {
                    if antialiased(img1, x, y, width, height, img2) || antialiased(img2, x, y, width, height, img1) {
                        draw(pos, 255, 255, 0)
                        flags[y * width + x] = 2
                        aa += 1
                    } else {
                        draw(pos, 255, 0, 0)
                        flags[y * width + x] = 1
                        diff += 1
                    }
                } else {
                    drawGray(pos)
                }
            }
        }
    }
    return (mask, diff, aa, map)
}

// --- regions -------------------------------------------------------------------------------------------------------

struct Box {
    var x0: Int, y0: Int, x1: Int, y1: Int  // inclusive pixel bounds

    func gap(_ other: Box) -> (Int, Int) {
        (max(0, max(other.x0 - x1, x0 - other.x1) - 1), max(0, max(other.y0 - y1, y0 - other.y1) - 1))
    }

    func union(_ other: Box) -> Box {
        Box(x0: min(x0, other.x0), y0: min(y0, other.y0), x1: max(x1, other.x1), y1: max(y1, other.y1))
    }
}

/// Hot cells (differing pixels at least hotRatio of the cell), 8-connected into regions bounded by their differing
/// pixels; boxes with a gap under `merge` pixels are merged until none is left.
func regions(mask: [UInt8], width: Int, height: Int, cell: Int, hotRatio: Double, merge: Int) -> [Box] {
    let cols = (width + cell - 1) / cell, rows = (height + cell - 1) / cell
    var count = [Int](repeating: 0, count: cols * rows)
    var bounds = [Box](repeating: Box(x0: Int.max, y0: Int.max, x1: -1, y1: -1), count: cols * rows)
    for y in 0..<height {
        let cy = y / cell
        for x in 0..<width where mask[y * width + x] == 1 {
            let c = cy * cols + x / cell
            count[c] += 1
            bounds[c] = Box(x0: min(bounds[c].x0, x), y0: min(bounds[c].y0, y),
                            x1: max(bounds[c].x1, x), y1: max(bounds[c].y1, y))
        }
    }
    var hot = [Bool](repeating: false, count: cols * rows)
    for cy in 0..<rows {
        for cx in 0..<cols {
            let area = (min(cell, width - cx * cell)) * (min(cell, height - cy * cell))
            let c = cy * cols + cx
            hot[c] = count[c] > 0 && Double(count[c]) >= hotRatio * Double(area)
        }
    }
    var seen = [Bool](repeating: false, count: cols * rows)
    var boxes: [Box] = []
    for start in 0..<(cols * rows) where hot[start] && !seen[start] {
        var box = bounds[start]
        var stack = [start]
        seen[start] = true
        while let c = stack.popLast() {
            box = box.union(bounds[c])
            let cx = c % cols, cy = c / cols
            for dy in -1...1 {
                for dx in -1...1 {
                    let nx = cx + dx, ny = cy + dy
                    if nx < 0 || ny < 0 || nx >= cols || ny >= rows { continue }
                    let n = ny * cols + nx
                    if hot[n] && !seen[n] {
                        seen[n] = true
                        stack.append(n)
                    }
                }
            }
        }
        boxes.append(box)
    }
    var merged = true
    while merged {
        merged = false
        var i = 0
        while i < boxes.count {
            var j = i + 1
            while j < boxes.count {
                let (gx, gy) = boxes[i].gap(boxes[j])
                if gx < merge && gy < merge {
                    boxes[i] = boxes[i].union(boxes[j])
                    boxes.remove(at: j)
                    merged = true
                } else {
                    j += 1
                }
            }
            i += 1
        }
    }
    return boxes
}

func countDiff(_ mask: [UInt8], width: Int, box: Box) -> Int {
    var total = 0
    for y in box.y0...box.y1 {
        for x in box.x0...box.x1 where mask[y * width + x] == 1 { total += 1 }
    }
    return total
}

/// The most frequent colour of the box at 5 bits per channel, as the mean RGB of the pixels in that bucket.
func dominantColor(_ raster: Raster, _ box: Box) -> [Int] {
    var counts = [Int](repeating: 0, count: 32768)
    var sums = [Int](repeating: 0, count: 32768 * 3)
    let p = raster.pixels
    for y in box.y0...box.y1 {
        for x in box.x0...box.x1 {
            let pos = (y * raster.width + x) * 4
            let r = Int(p[pos]), g = Int(p[pos + 1]), b = Int(p[pos + 2])
            let bucket = (r >> 3) << 10 | (g >> 3) << 5 | (b >> 3)
            counts[bucket] += 1
            sums[bucket * 3] += r; sums[bucket * 3 + 1] += g; sums[bucket * 3 + 2] += b
        }
    }
    var best = 0
    for bucket in 1..<32768 where counts[bucket] > counts[best] { best = bucket }
    let n = Double(max(1, counts[best]))
    return (0..<3).map { Int((Double(sums[best * 3 + $0]) / n).rounded()) }
}

// --- main ----------------------------------------------------------------------------------------------------------

let arguments = Array(CommandLine.arguments.dropFirst())
guard arguments.count == 1 else { fail("usage: ui_compare.swift <request JSON or path to a JSON file>", code: 2) }
let requestData: Data
if arguments[0].hasPrefix("{") {
    requestData = arguments[0].data(using: .utf8)!
} else if let data = FileManager.default.contents(atPath: arguments[0]) {
    requestData = data
} else {
    fail("cannot read the request file \(arguments[0])", code: 2)
}
guard let request = (try? JSONSerialization.jsonObject(with: requestData)) as? [String: Any] else {
    fail("the request is not a JSON object", code: 2)
}

func text(_ key: String) -> String {
    guard let value = request[key] as? String, !value.isEmpty else { fail("the request has no \(key)", code: 2) }
    return value
}

func number(_ key: String, _ fallback: Double) -> Double { (request[key] as? NSNumber)?.doubleValue ?? fallback }

func cropOf(_ key: String) -> (Double, Double) {
    let values = ((request["crop"] as? [String: Any])?[key] as? [NSNumber])?.map { $0.doubleValue } ?? []
    return values.count == 2 ? (values[0], values[1]) : (0, 0)
}

let designPath = text("design"), appPath = text("app"), outDir = text("out_dir")
let widthCap = Int(number("width_cap", 1170))
let threshold = number("threshold", 0.1)
let cell = max(1, Int(number("cell", 16)))
let hotRatio = number("hot_ratio", 0.04)
let mergeDistance = Int(number("merge", 16))
let maxRegions = max(0, Int(number("max_regions", 12)))
let pad = max(0, Int(number("pad", 16)))
let cropMaxSide = max(1, Int(number("crop_max_side", 800)))

let designImage = readImage(designPath)
let appImage = readImage(appPath)
let (designTop, designBottom) = cropOf("design")
let (appTop, appBottom) = cropOf("app")
let locateOn = (request["locate"] as? Bool) ?? true
let designAspect = Double(designImage.height) / Double(designImage.width)
let appAspect = Double(appImage.height) / Double(appImage.width)
var design: Raster
var app: Raster
var located: Any = NSNull()

func round3(_ value: Double) -> Double { (value * 1000).rounded() / 1000 }

if let align = request["align"] as? [String: Any], let scale = (align["scale"] as? NSNumber)?.doubleValue,
   let dx = (align["dx"] as? NSNumber)?.doubleValue, let dy = (align["dy"] as? NSNumber)?.doubleValue, scale > 0 {
    // Placed by the labels both images show (scripts/ui_compare.py text_align): app = scale * design + (dx, dy) in
    // the source pixels. The frame is drawn at the app's density; the part outside the shot is not compared.
    let factor = min(1.0, Double(max(1, widthCap)) / Double(appImage.width))
    let needle = prepare(designImage, width: max(1, Int((Double(designImage.width) * scale * factor).rounded())),
                         top: 0, bottom: 0, label: "design")
    let hayWidth = max(1, Int((Double(appImage.width) * factor).rounded()))
    let hay = prepare(appImage, width: hayWidth, top: appTop, bottom: appBottom, label: "app")
    let fullHeight = max(1, Int((Double(appImage.height) * Double(hayWidth) / Double(appImage.width)).rounded()))
    let cutTop = Int((Double(fullHeight) * appTop).rounded())
    let cut = overlap(needle, hay, (x: Int((dx * factor).rounded()), y: Int((dy * factor).rounded()) - cutTop, score: 0))
    design = cut.needle
    app = cut.hay
    located = ["mode": "text", "in": "app", "box": cut.box, "scale": round3(scale),
               "design_rows_outside": cut.rows, "design_cols_outside": cut.cols]
} else if locateOn && designAspect < partialAspect * appAspect {
    // The frame is part of the screen (a card, a sheet, a component) and has no status bar: no crop of the design.
    // Two readings of its size: it spans the screen width (scaled to the common width), or it keeps the app's pixel
    // density (export scale = device scale, a narrower component). The better correlation wins.
    let common = min(designImage.width, appImage.width, max(1, widthCap))
    let wideDesign = prepare(designImage, width: common, top: 0, bottom: 0, label: "design")
    let wideApp = prepare(appImage, width: common, top: appTop, bottom: appBottom, label: "app")
    var best = (mode: "part", design: wideDesign, hay: wideApp, place: (x: 0, y: 0, score: -2.0))
    if wideDesign.height <= wideApp.height {
        best.place = locate(wideDesign, in: wideApp)
    }
    if designImage.width < appImage.width {
        let factor = min(1.0, Double(max(1, widthCap)) / Double(appImage.width))
        let nativeDesign = prepare(designImage, width: max(1, Int((Double(designImage.width) * factor).rounded())),
                                   top: 0, bottom: 0, label: "design")
        let nativeApp = prepare(appImage, width: max(1, Int((Double(appImage.width) * factor).rounded())),
                                top: appTop, bottom: appBottom, label: "app")
        if nativeDesign.height <= nativeApp.height {
            let place = locate(nativeDesign, in: nativeApp)
            if place.score > best.place.score {
                best = (mode: "component", design: nativeDesign, hay: nativeApp, place: place)
            }
        }
    }
    if best.place.score > -2 {
        let cut = overlap(best.design, best.hay, best.place)
        design = cut.needle
        app = cut.hay
        located = ["mode": best.mode, "in": "app", "box": cut.box, "score": round3(best.place.score),
                   "design_rows_outside": cut.rows, "design_cols_outside": cut.cols]
    } else {
        design = wideDesign
        app = wideApp
    }
} else if locateOn && appAspect < partialAspect * designAspect {
    // The frame is a whole scrolling page and the shot one viewport: the shot is located in the frame.
    let common = min(designImage.width, appImage.width, max(1, widthCap))
    let page = prepare(designImage, width: common, top: designTop, bottom: 0, label: "design")
    let shot = prepare(appImage, width: common, top: appTop, bottom: appBottom, label: "app")
    let place = locate(shot, in: page)
    let cut = overlap(shot, page, place)
    design = cut.hay
    app = cut.needle
    located = ["mode": "page", "in": "design", "box": cut.box, "score": round3(place.score),
               "app_rows_outside": cut.rows]
} else {
    let common = min(designImage.width, appImage.width, max(1, widthCap))
    design = prepare(designImage, width: common, top: designTop, bottom: designBottom, label: "design")
    app = prepare(appImage, width: common, top: appTop, bottom: appBottom, label: "app")
}
let width = design.width
let height = min(design.height, app.height)

let result = pixelmatch(design, app, height: height, threshold: threshold)
let boxes = regions(mask: result.mask, width: width, height: height, cell: cell, hotRatio: hotRatio,
                    merge: mergeDistance)
var ranked = boxes.map { (box: $0, diff: countDiff(result.mask, width: width, box: $0)) }
ranked.sort { $0.diff != $1.diff ? $0.diff > $1.diff : ($0.box.y0, $0.box.x0) < ($1.box.y0, $1.box.x0) }
ranked = Array(ranked.prefix(maxRegions))

let gap = 16
let sideBySide = Raster(width: width * 3 + gap * 2, height: max(design.height, app.height))
sideBySide.blit(design, x: 0, y: 0)
sideBySide.blit(app, x: width + gap, y: 0)
sideBySide.blit(result.map, x: 2 * (width + gap), y: 0)

let overlay = Raster(width: width, height: max(design.height, app.height))
overlay.blit(app, x: 0, y: 0)
for y in 0..<design.height {
    for i in 0..<(width * 4) {
        let pos = y * width * 4 + i
        overlay.pixels[pos] = UInt8((Int(design.pixels[pos]) + Int(overlay.pixels[pos]) + 1) / 2)
    }
}

let prepped = outDir + "/prepped"
try? FileManager.default.createDirectory(atPath: prepped, withIntermediateDirectories: true,
                                         attributes: [.posixPermissions: 0o700])
writePNG(sideBySide, outDir + "/side-by-side.png")
writePNG(overlay, outDir + "/overlay.png")
writePNG(result.map, outDir + "/diff.png")

var regionItems: [[String: Any]] = []
for (index, item) in ranked.enumerated() {
    let id = "r\(index + 1)"
    let b = item.box
    let px0 = max(0, b.x0 - pad), py0 = max(0, b.y0 - pad)
    let px1 = min(width - 1, b.x1 + pad), py1 = min(height - 1, b.y1 + pad)
    let crops = ["design": "prepped/\(id)-design.png", "app": "prepped/\(id)-app.png"]
    writePNG(design.crop(x: px0, y: py0, width: px1 - px0 + 1, height: py1 - py0 + 1).shrunk(maxSide: cropMaxSide),
             outDir + "/" + crops["design"]!)
    writePNG(app.crop(x: px0, y: py0, width: px1 - px0 + 1, height: py1 - py0 + 1).shrunk(maxSide: cropMaxSide),
             outDir + "/" + crops["app"]!)
    regionItems.append(["id": id, "box": [b.x0, b.y0, b.x1 - b.x0 + 1, b.y1 - b.y0 + 1], "diff_pixels": item.diff,
                        "design_color": dominantColor(design, b), "app_color": dominantColor(app, b),
                        "crops": crops])
}

let summary: [String: Any] = [
    "width": width, "height": height, "height_design": design.height, "height_app": app.height,
    "source": ["design": [designImage.width, designImage.height], "app": [appImage.width, appImage.height]],
    "diff_pixels": result.diff, "aa_pixels": result.aa, "located": located,
    "files": ["side_by_side": "side-by-side.png", "overlay": "overlay.png", "diff": "diff.png"],
    "regions": regionItems,
]
guard let data = try? JSONSerialization.data(withJSONObject: summary, options: [.sortedKeys]),
      let line = String(data: data, encoding: .utf8) else {
    fail("cannot encode the result")
}
print(line)
