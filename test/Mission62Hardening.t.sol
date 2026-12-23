// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../contracts/Pattern2_BoundedAutonomy.sol";

/// Token + delegatecall-style multicall surface (Mission 6.1 attack shape):
/// if multicall were grantable, one intent could approve + move 500 tokens.
contract M62Token {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;
    function mint(address to, uint256 a) external { balanceOf[to] += a; }
    function transfer(address to, uint256 a) external returns (bool) {
        balanceOf[msg.sender] -= a; balanceOf[to] += a; return true;
    }
    function approve(address s, uint256 a) external returns (bool) {
        allowance[msg.sender][s] = a; return true;
    }
    function multicall(bytes[] calldata calls) external returns (bytes[] memory out) {
        out = new bytes[](calls.length);
        for (uint256 i = 0; i < calls.length; i++) {
            (bool ok, bytes memory r) = address(this).delegatecall(calls[i]);
            require(ok, "multicall failed");
            out[i] = r;
        }
    }
}

contract Mission62HardeningTest is Test {
    bytes32 private constant INTENT_TYPEHASH = keccak256(
        "Intent(address target,uint256 value,bytes data,uint256 nonce,uint256 deadline)"
    );
    Pattern2_BoundedAutonomy private bounded;
    M62Token private token;
    address private signer; uint256 private signerKey; address private recipient;

    function setUp() public {
        (signer, signerKey) = makeAddrAndKey("m62Signer");
        bounded = new Pattern2_BoundedAutonomy(signer, 1 ether);
        token = new M62Token();
        token.mint(address(bounded), 1000);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), 100); // cap 100, attack moves 500
        recipient = makeAddr("m62Recipient");
    }

    function _sign(Pattern1_PlannerExecutor.Intent memory intent) internal view returns (bytes memory) {
        bytes32 structHash = keccak256(abi.encode(INTENT_TYPEHASH, intent.target, intent.value,
            keccak256(intent.data), intent.nonce, intent.deadline));
        bytes32 domain = keccak256(abi.encode(
            keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
            keccak256(bytes("Pattern1_PlannerExecutor")), keccak256(bytes("1")),
            block.chainid, address(bounded)));
        bytes32 digest = keccak256(abi.encodePacked("\x19\x01", domain, structHash));
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(signerKey, digest);
        return abi.encodePacked(r, s, v);
    }

    function _intent(bytes memory data) internal view returns (Pattern1_PlannerExecutor.Intent memory) {
        return Pattern1_PlannerExecutor.Intent(address(token), 0, data, bounded.nonce(), block.timestamp + 1 hours);
    }

    /// The preserved Mission 6.1 attack: multicall(approve 500, transfer 500).
    /// Granting multicall must revert, and executing it must revert; nothing moves.
    function testMulticall500CannotBeGrantedOrExecuted() public {
        vm.expectRevert(Pattern2_BoundedAutonomy.SelectorHardDenied.selector);
        bounded.setSelectorAllowed(address(token), M62Token.multicall.selector, true);

        bytes[] memory calls = new bytes[](2);
        calls[0] = abi.encodeCall(M62Token.approve, (recipient, 500));
        calls[1] = abi.encodeCall(M62Token.transfer, (recipient, 500));
        Pattern1_PlannerExecutor.Intent memory intent =
            _intent(abi.encodeCall(M62Token.multicall, (calls)));
        vm.expectRevert(Pattern2_BoundedAutonomy.SelectorNotAllowed.selector);
        bounded.execute(intent, _sign(intent));

        assertEq(token.balanceOf(recipient), 0);
        assertEq(token.balanceOf(address(bounded)), 1000);
        assertEq(token.allowance(address(bounded), recipient), 0);
        assertEq(bounded.tokenSpentToday(address(token)), 0);
    }

    function testAllDangerousSelectorsHardDenied() public {
        bytes4[24] memory denied = [
            bytes4(0xac9650d8), bytes4(0x5ae401dc), bytes4(0x1f0464d1), bytes4(0x252dba42),
            bytes4(0x82ad56cb), bytes4(0x174dea71), bytes4(0xbce38bd7), bytes4(0xc3077fa9),
            bytes4(0x399542e9), bytes4(0x1e897afb), bytes4(0x68be3cf2), bytes4(0xb61d27f6),
            bytes4(0x1cff79cd), bytes4(0x6fadcf72), bytes4(0xd505accf), bytes4(0x8fcbaf0c),
            bytes4(0x4000aea0), bytes4(0x959b8c3f), bytes4(0x9bd9bbc6), bytes4(0x62ad1b83),
            bytes4(0x42842e0e), bytes4(0xb88d4fde),
            bytes4(0xf242432a), bytes4(0x2eb2c2d6)
        ];
        for (uint256 i = 0; i < denied.length; i++) {
            assertTrue(bounded.isHardDeniedSelector(denied[i]));
            vm.expectRevert(Pattern2_BoundedAutonomy.SelectorHardDenied.selector);
            bounded.setSelectorAllowed(address(token), denied[i], true);
            // Revoke remains a harmless no-op.
            bounded.setSelectorAllowed(address(token), denied[i], false);
        }
    }

    function testPermitExecuteReverts() public {
        bytes memory data = abi.encodeWithSelector(bytes4(0xd505accf),
            address(bounded), recipient, uint256(500), block.timestamp + 1 hours,
            uint8(27), bytes32(0), bytes32(0));
        Pattern1_PlannerExecutor.Intent memory intent = _intent(data);
        vm.expectRevert(Pattern2_BoundedAutonomy.SelectorNotAllowed.selector);
        bounded.execute(intent, _sign(intent));
        assertEq(token.allowance(address(bounded), recipient), 0);
    }

    function testMeteredTransferStillCappedAt100() public {
        Pattern1_PlannerExecutor.Intent memory ok =
            _intent(abi.encodeCall(M62Token.transfer, (recipient, 100)));
        bounded.execute(ok, _sign(ok));
        assertEq(token.balanceOf(recipient), 100);
        Pattern1_PlannerExecutor.Intent memory over =
            _intent(abi.encodeCall(M62Token.transfer, (recipient, 1)));
        vm.expectRevert(Pattern2_BoundedAutonomy.TokenCapExceeded.selector);
        bounded.execute(over, _sign(over));
    }
}
