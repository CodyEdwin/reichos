//! rpkg — ReichOS package manager (pacman-compatible, Rust implementation).

pub mod cli;
pub mod config;
pub mod db;
pub mod model;
pub mod repo;
pub mod resolve;
pub mod transaction;
pub mod vercmp;
