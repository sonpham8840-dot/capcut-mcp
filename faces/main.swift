// capcut-faces: find faces in video frames / images with Apple Vision (no permissions needed).
// usage: capcut-faces <requests.json>   requests = [{"path": "...", "t": 1.25}, ...]  (t ignored for images)
// prints JSON [{"path", "t", "w", "h", "faces": [{"x","y","w","h","conf"}]}] with boxes normalised 0..1,
// origin top-left, in the picture as displayed (rotation applied).
import AVFoundation
import CoreGraphics
import Foundation
import ImageIO
import Vision

struct Req: Decodable { let path: String; let t: Double? }

func faces(_ img: CGImage) -> [[String: Double]] {
    let r = VNDetectFaceRectanglesRequest()
    let h = VNImageRequestHandler(cgImage: img, options: [:])
    try? h.perform([r])
    return (r.results ?? []).map { o in
        let b = o.boundingBox  // normalised, origin bottom-left
        return ["x": b.minX, "y": 1 - b.maxY, "w": b.width, "h": b.height, "conf": Double(o.confidence)]
    }
}

let args = CommandLine.arguments
guard args.count >= 2, let data = FileManager.default.contents(atPath: args[1]),
      let reqs = try? JSONDecoder().decode([Req].self, from: data) else {
    FileHandle.standardError.write("usage: capcut-faces <requests.json>\n".data(using: .utf8)!); exit(2)
}
var gens: [String: AVAssetImageGenerator] = [:]
var out: [[String: Any]] = []
let imageExt: Set<String> = ["png", "jpg", "jpeg", "heic", "tif", "tiff", "webp", "bmp", "gif"]
for q in reqs {
    var row: [String: Any] = ["path": q.path, "t": q.t ?? 0]
    var cg: CGImage? = nil
    let url = URL(fileURLWithPath: q.path)
    if imageExt.contains(url.pathExtension.lowercased()) {
        if let src = CGImageSourceCreateWithURL(url as CFURL, nil) { cg = CGImageSourceCreateImageAtIndex(src, 0, nil) }
    } else {
        let g: AVAssetImageGenerator
        if let x = gens[q.path] { g = x } else {
            g = AVAssetImageGenerator(asset: AVURLAsset(url: url))
            g.appliesPreferredTrackTransform = true
            g.requestedTimeToleranceBefore = CMTime(value: 1, timescale: 25)
            g.requestedTimeToleranceAfter = CMTime(value: 1, timescale: 25)
            g.maximumSize = CGSize(width: 1280, height: 1280)
            gens[q.path] = g
        }
        cg = try? g.copyCGImage(at: CMTime(seconds: q.t ?? 0, preferredTimescale: 600), actualTime: nil)
    }
    if let img = cg {
        row["w"] = img.width; row["h"] = img.height; row["faces"] = faces(img)
    } else {
        row["error"] = "could not read a frame"
    }
    out.append(row)
}
let js = try! JSONSerialization.data(withJSONObject: out, options: [])
FileHandle.standardOutput.write(js)
