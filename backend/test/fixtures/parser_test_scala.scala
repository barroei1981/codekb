package demo

import scala.util.Try

trait Greeter {
  def greet(name: String): String
}

object Registry {
  val Limit = 3

  def lookup(key: String, fallback: Int = 0): Int = {
    helper(key)
    fallback
  }

  private def helper(key: String) = key.length
}

class Service(repo: Registry.type) extends Base with Greeter {
  def greet(name: String): String = {
    val other = new Printer(name)
    other.print()
    Registry.lookup(name)
    this.format(name)
  }

  protected def format(name: String): String = name
}

case class Point(x: Int, y: Int)

enum Color {
  case Red, Green
}

def topLevel[A](items: List[A])(using ord: Ordering[A]): Unit = {
  items.map(item => topLevel(Nil))
}

class Printer(name: String) {
  def print(): Unit = ()
}
