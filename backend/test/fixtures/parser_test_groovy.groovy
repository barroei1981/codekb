package demo

import groovy.util.logging.Slf4j

interface Greeter {
    String greet(String name)
}

enum Color { RED, GREEN }

class Service extends Base implements Greeter {
    private int count = 0
    static final String NAME = 'x'

    Service(int count) {
        this.count = count
    }

    String greet(String name) {
        def other = new Printer(name)
        other.print()
        format(name)
        this.format(name)
        Registry.lookup(name)
        println "done"
    }

    private def format(name) {
        return name
    }

    static void main(String[] args) {
        new Service(1).greet('a')
    }
}

def helper(value) {
    println value
}

helper(1)
println 'top'

class Printer {
    Printer(String name) {
    }

    void print() {
    }
}

class Registry {
    static String lookup(String key) {
        return key
    }
}
