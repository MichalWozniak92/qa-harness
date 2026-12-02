// ocr_vision.swift: text lines of screenshots and video frames, for test account masking (decision 2026-12-02).
//
// Usage: /usr/bin/swift scripts/ocr_vision.swift <image> [<image> ...]
//        /usr/bin/swift scripts/ocr_vision.swift --check
// Runs the macOS Vision framework (VNRecognizeTextRequest, accurate level, no language correction, no minimum text
// height) on every image and prints one JSON object per image, one per line, on stdout:
//   {"path": ..., "width": px, "height": px, "lines": [{"text": ..., "confidence": 0-1, "box": [x, y, w, h]}]}
// Boxes are pixels with the origin at the top left. Many images go in one call: compiling the script costs seconds.
// An image that cannot be read or recognised gets {"path": ..., "error": ...} on stdout and a message on stderr, and
// the script exits 1 after the other images; usage errors exit 2. `--check` only creates a request and prints
// {"check": "ok", "revision": n}, so a caller can tell that OCR works before it changes any file. Nothing is written
// to disk.
import CoreGraphics
import Foundation
import ImageIO
import Vision

func emit(_ object: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]),
          let line = String(data: data, encoding: .utf8) else {
        complain("cannot encode the result")
        exit(1)
    }
    print(line)
}

func complain(_ message: String) {
    FileHandle.standardError.write("ocr_vision: \(message)\n".data(using: .utf8)!)
}

func textRequest() -> VNRecognizeTextRequest {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.minimumTextHeight = 0
    return request
}

/// OCR of one image; false when it could not be read or recognised.
func recognise(_ path: String) -> Bool {
    let url = URL(fileURLWithPath: path)
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        complain("cannot read image \(path)")
        emit(["path": path, "error": "cannot read image"])
        return false
    }
    let width = Double(image.width)
    let height = Double(image.height)
    let request = textRequest()
    do {
        try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
    } catch {
        complain("text recognition failed for \(path): \(error.localizedDescription)")
        emit(["path": path, "error": "text recognition failed"])
        return false
    }
    var lines: [[String: Any]] = []
    for observation in request.results ?? [] {
        guard let candidate = observation.topCandidates(1).first else { continue }
        let box = observation.boundingBox  // normalised, origin at the bottom left
        let x = (box.minX * width).rounded(.down)
        let y = ((1 - box.maxY) * height).rounded(.down)
        let w = (box.maxX * width).rounded(.up) - x
        let h = ((1 - box.minY) * height).rounded(.up) - y
        lines.append(["text": candidate.string, "confidence": Double(candidate.confidence),
                      "box": [Int(x), Int(y), Int(w), Int(h)]])
    }
    emit(["path": path, "width": image.width, "height": image.height, "lines": lines])
    return true
}

let paths = Array(CommandLine.arguments.dropFirst())
if paths.isEmpty {
    complain("usage: swift ocr_vision.swift <image> [<image> ...] | --check")
    exit(2)
}
if paths == ["--check"] {
    emit(["check": "ok", "revision": textRequest().revision])
    exit(0)
}
var failed = 0
for path in paths {
    let ok = autoreleasepool { recognise(path) }  // frees each image before the next one (long recordings)
    if !ok {
        failed += 1
    }
}
exit(failed == 0 ? 0 : 1)
