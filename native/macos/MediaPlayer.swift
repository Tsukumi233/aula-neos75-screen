import AppKit
import Foundation

typealias JSON = [String: Any]
typealias AE = NSAppleEventDescriptor
func fourCC(_ string: String) -> UInt32 {
    string.utf8.reduce(0) { ($0 << 8) | UInt32($1) }
}

// Both players publish these property codes in their scripting dictionaries. Target the PID,
// so a quit between enumeration and send cannot relaunch the app.
func propertySpec(_ key: String, of parent: AE = .null()) -> AE {
    let record = AE.record()
    record.setDescriptor(AE(typeCode: fourCC("prop")), forKeyword: fourCC("want"))
    record.setDescriptor(AE(enumCode: fourCC("prop")), forKeyword: fourCC("form"))
    record.setDescriptor(AE(typeCode: fourCC(key)), forKeyword: fourCC("seld"))
    record.setDescriptor(parent, forKeyword: fourCC("from"))
    return record.coerce(toDescriptorType: fourCC("obj "))!
}

func player(_ app: NSRunningApplication, spotify: Bool) throws -> JSON {
    let target = AE(processIdentifier: app.processIdentifier)
    func get(_ key: String, of parent: AE = .null()) throws -> AE {
        let event = AE(eventClass: fourCC("core"), eventID: fourCC("getd"), targetDescriptor: target,
                       returnID: -1, transactionID: 0)
        event.setParam(propertySpec(key, of: parent), forKeyword: fourCC("----"))
        let reply = try event.sendEvent(options: [.waitForReply, .neverInteract], timeout: 1)
        let error = reply.paramDescriptor(forKeyword: fourCC("errn"))?.int32Value ?? 0
        if error != 0 { throw NSError(domain: NSOSStatusErrorDomain, code: Int(error)) }
        return reply.paramDescriptor(forKeyword: fourCC("----")) ?? .null()
    }
    return try trackSnapshot(spotify: spotify, read: get)
}

// The two dictionaries use the same property codes, but only Spotify reports duration in ms.
func trackSnapshot(spotify: Bool, read: (String, AE) throws -> AE) throws -> JSON {
    let state = try read("pPlS", .null()).enumCodeValue
    var data: JSON = ["status": "ok", "app": spotify ? "Spotify" : "Apple Music",
                      "source": spotify ? "com.spotify.client" : "com.apple.Music", "has_media": false]
    guard state != fourCC("kPSS") else { return data }
    let track = propertySpec("pTrk")
    let title = try read("pnam", track).stringValue ?? ""
    guard !title.isEmpty else { return data }
    data["title"] = title
    data["artist"] = try read("pArt", track).stringValue ?? ""
    data["album"] = try read("pAlb", track).stringValue ?? ""
    data["playing"] = state == fourCC("kPSP")
    data["pos"] = try read("pPos", .null()).doubleValue
    data["dur"] = try read("pDur", track).doubleValue / (spotify ? 1000 : 1)
    data["has_media"] = true
    return data
}

func mediaSnapshot() -> JSON {
    var paused: JSON?, idle: JSON?, failure: JSON?
    for id in ["com.apple.Music", "com.spotify.client"] {
        guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: id).first else { continue }
        do {
            let row = try player(app, spotify: id == "com.spotify.client")
            if row["playing"] as? Bool == true { return row }
            if row["has_media"] as? Bool == true { paused = row } else { idle = row }
        } catch let e as NSError {
            failure = ["status": e.code == -1743 ? "permission_denied" : "device_error",
                       "source": id, "message": e.localizedDescription]
        }
    }
    return paused ?? failure ?? idle ?? ["status": "not_running"]
}
