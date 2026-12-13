import Foundation
import CoreMedia

/// One HEVC access unit copied out of the toolkit's sample buffer.
///
/// `data` is length-prefixed NAL units (4-byte big-endian lengths), exactly as
/// the glasses sent them. `parameterSets` holds the VPS/SPS/PPS, also
/// length-prefixed, so the server can start decoding from any keyframe.
struct HEVCPacket {
    let data: Data
    let parameterSets: Data?
    let isKeyframe: Bool
    let ptsMicros: Int64

    static func from(_ sample: CMSampleBuffer) -> HEVCPacket? {
        guard let block = CMSampleBufferGetDataBuffer(sample) else { return nil }
        let length = CMBlockBufferGetDataLength(block)
        guard length > 0 else { return nil }
        var bytes = Data(count: length)
        let status = bytes.withUnsafeMutableBytes { raw in
            CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: length,
                                       destination: raw.baseAddress!)
        }
        guard status == kCMBlockBufferNoErr else { return nil }

        var keyframe = true
        if let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
            as? [[CFString: Any]], let first = attachments.first,
           let notSync = first[kCMSampleAttachmentKey_NotSync] as? Bool {
            keyframe = !notSync
        }

        let pts = CMSampleBufferGetPresentationTimeStamp(sample)
        let micros = pts.isValid ? Int64(CMTimeGetSeconds(pts) * 1_000_000) : 0

        var params: Data?
        if keyframe, let format = CMSampleBufferGetFormatDescription(sample) {
            params = parameterSets(of: format)
        }
        return HEVCPacket(data: bytes, parameterSets: params, isKeyframe: keyframe, ptsMicros: micros)
    }

    private static func parameterSets(of format: CMFormatDescription) -> Data? {
        var count = 0
        guard CMVideoFormatDescriptionGetHEVCParameterSetAtIndex(
            format, parameterSetIndex: 0, parameterSetPointerOut: nil,
            parameterSetSizeOut: nil, parameterSetCountOut: &count,
            nalUnitHeaderLengthOut: nil) == noErr, count > 0 else { return nil }
        var out = Data()
        for i in 0..<count {
            var ptr: UnsafePointer<UInt8>?
            var size = 0
            guard CMVideoFormatDescriptionGetHEVCParameterSetAtIndex(
                format, parameterSetIndex: i, parameterSetPointerOut: &ptr,
                parameterSetSizeOut: &size, parameterSetCountOut: nil,
                nalUnitHeaderLengthOut: nil) == noErr, let ptr else { return nil }
            var len = UInt32(size).bigEndian
            out.append(Data(bytes: &len, count: 4))
            out.append(ptr, count: size)
        }
        return out
    }
}
