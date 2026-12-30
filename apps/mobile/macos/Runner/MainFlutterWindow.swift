import Cocoa
import FlutterMacOS

class MainFlutterWindow: NSWindow {
  override func awakeFromNib() {
    let flutterViewController = FlutterViewController()
    let windowFrame = self.frame
    self.contentViewController = flutterViewController
    self.setFrame(windowFrame, display: true)

    RegisterGeneratedPlugins(registry: flutterViewController)

    super.awakeFromNib()
    title = "企小帮"
    let available = screen?.visibleFrame.size ?? NSSize(width: 1280, height: 800)
    setContentSize(NSSize(width: min(1280, available.width * 0.95),
                          height: min(800, available.height * 0.90)))
    center()
  }
}
