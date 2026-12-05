// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../contracts/DemoToken.sol";

contract DemoTokenTest is Test {
    uint256 constant INITIAL_SUPPLY = 1_000_000e6;
    uint256 constant TRANSFER_AMOUNT = 1_000e6;

    address constant RECIPIENT = address(0xBEEF);
    address constant STRANGER = address(0xBAD);

    DemoToken token;

    function setUp() public {
        token = new DemoToken(INITIAL_SUPPLY);
    }

    function test_MetadataAndDecimalsArePinned() public view {
        assertEq(token.name(), "On-chain Agent Guard Demo Token");
        assertEq(token.symbol(), "OAGD");
        // The demo's amounts are written in base units, so the decimals are part of the
        // public contract: 6, not OpenZeppelin's default 18.
        assertEq(token.decimals(), 6);
    }

    function test_WholeSupplyIsMintedToTheDeployer() public view {
        assertEq(token.totalSupply(), INITIAL_SUPPLY);
        assertEq(token.balanceOf(address(this)), INITIAL_SUPPLY);
        assertEq(token.balanceOf(RECIPIENT), 0);
    }

    function test_NoMintEntryPointExists() public {
        // Fixed supply is a property of the contract, not of the deployer: a stranger must
        // not be able to create tokens through a `mint` selector, and the supply must not
        // move if one is ever added.
        vm.prank(STRANGER);
        (bool ok, ) = address(token).call(
            abi.encodeWithSignature("mint(address,uint256)", STRANGER, 1)
        );

        assertFalse(ok, "DemoToken must expose no mint entry point");
        assertEq(token.totalSupply(), INITIAL_SUPPLY);
        assertEq(token.balanceOf(STRANGER), 0);
    }

    function test_TransferReturnsTrueAndMovesTheDeclaredAmount() public {
        // The metered path in Pattern2 requires a 32-byte return value of 1 and charges the
        // amount it sent, so a plain transfer must do exactly that.
        (bool ok, bytes memory returndata) = address(token).call(
            abi.encodeWithSignature(
                "transfer(address,uint256)",
                RECIPIENT,
                TRANSFER_AMOUNT
            )
        );

        assertTrue(ok);
        assertEq(returndata.length, 32);
        assertEq(abi.decode(returndata, (bool)), true);
        assertEq(token.balanceOf(RECIPIENT), TRANSFER_AMOUNT);
        assertEq(token.balanceOf(address(this)), INITIAL_SUPPLY - TRANSFER_AMOUNT);
    }

    function test_TransferAboveBalanceReverts() public {
        // A partial or silent failure here would let the executor's metered path record a
        // spend that never moved, so the excess must revert and leave state untouched.
        uint256 tooMuch = INITIAL_SUPPLY + 1;

        vm.expectRevert(
            abi.encodeWithSignature(
                "ERC20InsufficientBalance(address,uint256,uint256)",
                address(this),
                INITIAL_SUPPLY,
                tooMuch
            )
        );
        token.transfer(RECIPIENT, tooMuch);

        assertEq(token.balanceOf(RECIPIENT), 0);
        assertEq(token.balanceOf(address(this)), INITIAL_SUPPLY);
        assertEq(token.totalSupply(), INITIAL_SUPPLY);
    }

    function test_ProxySlotsAreEmpty() public view {
        // The agent refuses a token with a non-zero EIP-1967 implementation or beacon slot.
        // A plain ERC-20 must leave both untouched, so this pins the deployment shape the
        // identity check depends on.
        bytes32 implementationSlot = bytes32(
            uint256(keccak256("eip1967.proxy.implementation")) - 1
        );
        bytes32 beaconSlot = bytes32(
            uint256(keccak256("eip1967.proxy.beacon")) - 1
        );

        assertEq(vm.load(address(token), implementationSlot), bytes32(0));
        assertEq(vm.load(address(token), beaconSlot), bytes32(0));
    }
}
