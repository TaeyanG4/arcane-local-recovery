//! Recovered client contracts. Python v21 remains the migration oracle.
pub mod creatures;
pub mod equipment;
pub mod fields;
pub mod local;
pub mod menu;
pub mod navigation;
pub mod rules;
pub mod runtime;
pub mod server;
pub mod shop;
pub mod store;
pub mod wire;
pub mod world;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Error(pub &'static str);
impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.0)
    }
}
impl std::error::Error for Error {}
impl From<rusqlite::Error> for Error {
    fn from(_: rusqlite::Error) -> Self {
        Self("SQLite operation failed")
    }
}
pub type Result<T> = std::result::Result<T, Error>;
