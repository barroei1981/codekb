import Foundation

protocol Greeter {
    func greet(name: String) -> String
}

struct Point {
    let x: Int
}

enum Color {
    case red
    case green
}

class Service: Base, Greeter {
    private let printer: Printer

    init(printer: Printer) {
        self.printer = printer
    }

    func greet(name: String) -> String {
        let other = Printer()
        other.output(name)
        self.format(name)
        Registry.lookup(name)
        printer.output(name)
        return format(name)
    }

    private func format(_ name: String) -> String {
        return name
    }

    static func make() -> Service {
        return Service(printer: Printer())
    }
}

extension Service {
    func farewell() {
        greet(name: "bye")
    }
}

func topLevel(value: Int = 0) {
    items.map { item in topLevel(value: item) }
}

class Printer {
    func output(_ text: String) {
    }
}

enum Registry {
    static func lookup(_ key: String) -> String {
        return key
    }
}
