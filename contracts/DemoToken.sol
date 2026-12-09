// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// @title DemoToken
/// @notice Fixed-supply ERC-20 for the Base Sepolia agent demo.
/// @dev Deliberately minimal and non-upgradeable. The entire supply is minted once in the
/// constructor; afterwards there is no mint, owner, pause or proxy surface. The metered path
/// in `Pattern2_BoundedAutonomy` needs a token whose `transfer` returns `true` and moves
/// exactly the declared amount, which OpenZeppelin's `ERC20` provides.
contract DemoToken is ERC20 {
    uint8 private constant DECIMALS = 6;

    /// @param initialSupply The entire supply, in base units (1 token = 1_000000).
    constructor(uint256 initialSupply)
        ERC20("On-chain Agent Guard Demo Token", "OAGD")
    {
        _mint(msg.sender, initialSupply);
    }

    /// @inheritdoc ERC20
    function decimals() public pure override returns (uint8) {
        return DECIMALS;
    }
}
