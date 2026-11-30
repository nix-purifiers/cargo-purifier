fn main() {
    // A dependency of each kind: one with no dependencies, and one whose
    // dependencies are for another target.
    let _ = home::cargo_home;
    println!("{}", itoa::Buffer::new().format(42));
}
