// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../contracts/Pattern2_BoundedAutonomy.sol";

/// Generic target: two ordinary selectors, receive() and fallback(), all
/// counted separately so a test can prove which entry point (if any) ran.
contract SelectorAdvTarget {
    uint256 public pingCalls;
    uint256 public otherCalls;
    uint256 public fallbackCalls;
    uint256 public receiveCalls;
    uint256 public received;
    uint256 public lastAmount;
    uint256 public lastFallbackDataLength;

    function ping(uint256 amount) external payable {
        pingCalls++;
        lastAmount = amount;
        received += msg.value;
    }

    function other() external payable {
        otherCalls++;
        received += msg.value;
    }

    receive() external payable {
        receiveCalls++;
        received += msg.value;
    }

    fallback() external payable {
        fallbackCalls++;
        lastFallbackDataLength = msg.data.length;
        received += msg.value;
    }
}

/// No receive(): empty calldata lands in fallback(), and so does any
/// selector the admin has (perhaps unwisely) granted.
contract SelectorAdvFallbackOnly {
    uint256 public fallbackCalls;
    uint256 public received;
    uint256 public lastDataLength;

    fallback() external payable {
        fallbackCalls++;
        lastDataLength = msg.data.length;
        received += msg.value;
    }
}

/// No fallback and no functions: only empty calldata can ever succeed.
contract SelectorAdvReceiveOnly {
    uint256 public receiveCalls;
    uint256 public received;

    receive() external payable {
        receiveCalls++;
        received += msg.value;
    }
}

/// @notice Mission 6.1 adversarial selector-policy coverage (reconstructed).
/// Complements SelectorPolicy.t.sol: every refusal is checked for side
/// effects (target not reached, nonce/counters untouched), and several
/// current behaviours are pinned on purpose rather than endorsed:
///  - selector grants survive target remove/re-add,
///  - the admin may still change policy while paused,
///  - there is no code-existence check on the generic path (an allowlisted
///    EOA with a grant receives value and the calldata is ignored),
///  - granting an unknown selector on a fallback target authorizes fallback,
///  - trailing calldata after a granted call's arguments is ignored.
contract SelectorPolicyAdversarialTest is Test {
    bytes32 private constant INTENT_TYPEHASH = keccak256(
        "Intent(address target,uint256 value,bytes data,uint256 nonce,uint256 deadline)"
    );

    bytes4 private constant UNKNOWN = 0xdeadbeef;

    Pattern2_BoundedAutonomy private bounded;
    SelectorAdvTarget private target;
    address private signer;
    uint256 private signerKey;
    address private recipient;

    function setUp() public {
        (signer, signerKey) = makeAddrAndKey("selectorAdvSigner");
        bounded = new Pattern2_BoundedAutonomy(signer, 1 ether);
        vm.deal(address(bounded), 10 ether);
        target = new SelectorAdvTarget();
        bounded.addTarget(address(target));
        recipient = makeAddr("selectorAdvRecipient");
    }

    // ---------------------------------------------------------------- helpers

    function _sign(Pattern1_PlannerExecutor.Intent memory intent)
        internal
        view
        returns (bytes memory)
    {
        bytes32 structHash = keccak256(
            abi.encode(
                INTENT_TYPEHASH,
                intent.target,
                intent.value,
                keccak256(intent.data),
                intent.nonce,
                intent.deadline
            )
        );
        bytes32 domain = keccak256(
            abi.encode(
                keccak256(
                    "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
                ),
                keccak256(bytes("Pattern1_PlannerExecutor")),
                keccak256(bytes("1")),
                block.chainid,
                address(bounded)
            )
        );
        bytes32 digest = keccak256(abi.encodePacked("\x19\x01", domain, structHash));
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(signerKey, digest);
        return abi.encodePacked(r, s, v);
    }

    function _intent(address to, uint256 value, bytes memory data, uint256 nonce)
        internal
        view
        returns (Pattern1_PlannerExecutor.Intent memory)
    {
        return Pattern1_PlannerExecutor.Intent({
            target: to,
            value: value,
            data: data,
            nonce: nonce,
            deadline: block.timestamp + 1 hours
        });
    }

    function _execute(address to, uint256 value, bytes memory data, uint256 nonce) internal {
        Pattern1_PlannerExecutor.Intent memory intent = _intent(to, value, data, nonce);
        bounded.execute(intent, _sign(intent));
    }

    function _expectExecuteRevert(
        address to,
        uint256 value,
        bytes memory data,
        uint256 nonce,
        bytes4 errorSelector
    ) internal {
        Pattern1_PlannerExecutor.Intent memory intent = _intent(to, value, data, nonce);
        vm.expectRevert(errorSelector);
        bounded.execute(intent, _sign(intent));
    }

    function _pingData(uint256 amount) internal pure returns (bytes memory) {
        return abi.encodeCall(SelectorAdvTarget.ping, (amount));
    }

    function _sel(string memory signature) internal pure returns (bytes4) {
        return bytes4(keccak256(bytes(signature)));
    }

    /// Admin grant attempt for a hard-denied selector must revert and leave
    /// no grant behind; revoking it afterwards is a harmless no-op.
    function _expectGrantHardDenied(bytes4 selector) internal {
        assertTrue(bounded.isHardDeniedSelector(selector));
        vm.expectRevert(Pattern2_BoundedAutonomy.SelectorHardDenied.selector);
        bounded.setSelectorAllowed(address(target), selector, true);
        assertFalse(bounded.allowedSelectors(address(target), selector));
        bounded.setSelectorAllowed(address(target), selector, false);
        assertFalse(bounded.allowedSelectors(address(target), selector));
    }

    // ------------------------------------------------------------ allowed path

    function test_AdvAllowedSelectorExecutesWithValueAndArgs() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _execute(address(target), 0.25 ether, _pingData(42), 0);
        assertEq(target.pingCalls(), 1);
        assertEq(target.lastAmount(), 42);
        assertEq(target.received(), 0.25 ether);
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.dailySpent(), 0.25 ether);
        assertEq(bounded.nonce(), 1);
    }

    function test_AdvAllowedExactFourByteSelectorExecutes() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.other.selector, true);
        bytes memory data = abi.encodeCall(SelectorAdvTarget.other, ());
        assertEq(data.length, 4);
        _execute(address(target), 0, data, 0);
        assertEq(target.otherCalls(), 1);
        assertEq(target.fallbackCalls(), 0);
    }

    /// A granted selector with truncated arguments passes policy but fails at
    /// the target; the whole execution (nonce and cap charge) rolls back.
    function test_AdvGrantedSelectorTruncatedArgsRevertsAndRollsBack() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            abi.encodePacked(SelectorAdvTarget.ping.selector),
            0,
            Pattern1_PlannerExecutor.CallFailed.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(bounded.nonce(), 0);
        assertEq(bounded.dailySpent(), 0);
        assertEq(address(bounded).balance, 10 ether);
    }

    // --------------------------------------------------------------- ungranted

    function test_AdvUngrantedSelectorRevertsWithoutSideEffects() public {
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(target.received(), 0);
        assertEq(bounded.nonce(), 0);
        assertEq(bounded.dailySpent(), 0);
    }

    function test_AdvUngrantedSiblingSelectorRevertsDespitePingGrant() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodeCall(SelectorAdvTarget.other, ()),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.otherCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_AdvGrantOnOneTargetDoesNotCoverAnotherTarget() public {
        SelectorAdvTarget second = new SelectorAdvTarget();
        bounded.addTarget(address(second));
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(second),
            0,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(second.pingCalls(), 0);
    }

    function test_AdvSelectorGrantDoesNotAllowlistTarget() public {
        SelectorAdvTarget stranger = new SelectorAdvTarget();
        bounded.setSelectorAllowed(address(stranger), SelectorAdvTarget.ping.selector, true);
        assertFalse(bounded.allowedTargets(address(stranger)));
        _expectExecuteRevert(
            address(stranger),
            0,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.TargetNotAllowed.selector
        );
        assertEq(stranger.pingCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    // ------------------------------------------- hard-denied grants (by admin)

    function test_AdvAdminCannotGrantApprove() public {
        _expectGrantHardDenied(_sel("approve(address,uint256)"));
    }

    function test_AdvAdminCannotGrantTransferFrom() public {
        _expectGrantHardDenied(_sel("transferFrom(address,address,uint256)"));
    }

    function test_AdvAdminCannotGrantTransfer() public {
        _expectGrantHardDenied(_sel("transfer(address,uint256)"));
    }

    function test_AdvAdminCannotGrantPermitErc2612() public {
        _expectGrantHardDenied(
            _sel("permit(address,address,uint256,uint256,uint8,bytes32,bytes32)")
        );
    }

    function test_AdvAdminCannotGrantPermitDai() public {
        _expectGrantHardDenied(
            _sel("permit(address,address,uint256,uint256,bool,uint8,bytes32,bytes32)")
        );
    }

    function test_AdvAdminCannotGrantMulticall() public {
        _expectGrantHardDenied(_sel("multicall(bytes[])"));
    }

    function test_AdvAdminCannotGrantMulticallVariantsAndAggregates() public {
        _expectGrantHardDenied(_sel("multicall(uint256,bytes[])"));
        _expectGrantHardDenied(_sel("multicall(bytes32,bytes[])"));
        _expectGrantHardDenied(_sel("aggregate((address,bytes)[])"));
        _expectGrantHardDenied(_sel("aggregate3((address,bool,bytes)[])"));
        _expectGrantHardDenied(_sel("aggregate3Value((address,bool,uint256,bytes)[])"));
        _expectGrantHardDenied(_sel("tryAggregate(bool,(address,bytes)[])"));
        _expectGrantHardDenied(_sel("blockAndAggregate((address,bytes)[])"));
        _expectGrantHardDenied(_sel("tryBlockAndAggregate(bool,(address,bytes)[])"));
        _expectGrantHardDenied(_sel("batch(bytes[])"));
        _expectGrantHardDenied(_sel("batchCall(bytes[])"));
        _expectGrantHardDenied(_sel("execute(address,uint256,bytes)"));
        _expectGrantHardDenied(_sel("execute(address,bytes)"));
        _expectGrantHardDenied(_sel("forward(address,bytes)"));
    }

    function test_AdvAdminCannotGrantErc1155SafeTransferFrom() public {
        _expectGrantHardDenied(
            _sel("safeTransferFrom(address,address,uint256,uint256,bytes)")
        );
    }

    function test_AdvAdminCannotGrantErc1155SafeBatchTransferFrom() public {
        _expectGrantHardDenied(
            _sel("safeBatchTransferFrom(address,address,uint256[],uint256[],bytes)")
        );
    }

    function test_AdvAdminCannotGrantErc721SafeTransferFromVariants() public {
        _expectGrantHardDenied(_sel("safeTransferFrom(address,address,uint256)"));
        _expectGrantHardDenied(_sel("safeTransferFrom(address,address,uint256,bytes)"));
    }

    function test_AdvAdminCannotGrantErc777Send() public {
        _expectGrantHardDenied(_sel("send(address,uint256,bytes)"));
    }

    function test_AdvAdminCannotGrantErc777OperatorSurfaces() public {
        _expectGrantHardDenied(_sel("operatorSend(address,address,uint256,bytes,bytes)"));
        _expectGrantHardDenied(_sel("authorizeOperator(address)"));
        _expectGrantHardDenied(_sel("transferAndCall(address,uint256,bytes)"));
    }

    function test_AdvAdminCannotGrantAllowanceAndOperatorSurfaces() public {
        _expectGrantHardDenied(_sel("increaseAllowance(address,uint256)"));
        _expectGrantHardDenied(_sel("decreaseAllowance(address,uint256)"));
        _expectGrantHardDenied(_sel("setApprovalForAll(address,bool)"));
    }

    /// The full known list, checked through the public view, and ordinary /
    /// native selectors confirmed not hard-denied.
    function test_AdvIsHardDeniedSelectorCoversFullKnownList() public view {
        string[30] memory denied = [
            "transfer(address,uint256)",
            "transferFrom(address,address,uint256)",
            "approve(address,uint256)",
            "increaseAllowance(address,uint256)",
            "decreaseAllowance(address,uint256)",
            "setApprovalForAll(address,bool)",
            "multicall(bytes[])",
            "multicall(uint256,bytes[])",
            "multicall(bytes32,bytes[])",
            "aggregate((address,bytes)[])",
            "aggregate3((address,bool,bytes)[])",
            "aggregate3Value((address,bool,uint256,bytes)[])",
            "tryAggregate(bool,(address,bytes)[])",
            "blockAndAggregate((address,bytes)[])",
            "tryBlockAndAggregate(bool,(address,bytes)[])",
            "batch(bytes[])",
            "batchCall(bytes[])",
            "execute(address,uint256,bytes)",
            "execute(address,bytes)",
            "forward(address,bytes)",
            "permit(address,address,uint256,uint256,uint8,bytes32,bytes32)",
            "permit(address,address,uint256,uint256,bool,uint8,bytes32,bytes32)",
            "safeTransferFrom(address,address,uint256)",
            "safeTransferFrom(address,address,uint256,bytes)",
            "transferAndCall(address,uint256,bytes)",
            "authorizeOperator(address)",
            "send(address,uint256,bytes)",
            "operatorSend(address,address,uint256,bytes,bytes)",
            "safeTransferFrom(address,address,uint256,uint256,bytes)",
            "safeBatchTransferFrom(address,address,uint256[],uint256[],bytes)"
        ];
        for (uint256 i = 0; i < denied.length; i++) {
            assertTrue(bounded.isHardDeniedSelector(_sel(denied[i])), denied[i]);
        }
        assertFalse(bounded.isHardDeniedSelector(SelectorAdvTarget.ping.selector));
        assertFalse(bounded.isHardDeniedSelector(SelectorAdvTarget.other.selector));
        assertFalse(bounded.isHardDeniedSelector(bytes4(0)));
        assertFalse(bounded.isHardDeniedSelector(UNKNOWN));
    }

    /// Hard-deny applies even when pre-provisioning a target that is not
    /// allowlisted (and even one with no code).
    function test_AdvAdminCannotPreProvisionHardDeniedOnStrangerOrEoa() public {
        SelectorAdvTarget stranger = new SelectorAdvTarget();
        address eoa = makeAddr("selectorAdvEoaHardDenied");
        bytes4 permit = _sel("permit(address,address,uint256,uint256,uint8,bytes32,bytes32)");

        vm.expectRevert(Pattern2_BoundedAutonomy.SelectorHardDenied.selector);
        bounded.setSelectorAllowed(address(stranger), permit, true);
        vm.expectRevert(Pattern2_BoundedAutonomy.SelectorHardDenied.selector);
        bounded.setSelectorAllowed(eoa, _sel("multicall(bytes[])"), true);
        assertFalse(bounded.allowedSelectors(address(stranger), permit));
    }

    /// Executing hard-denied selectors (never grantable) is refused before
    /// the target is reached: allowance selectors keep TokenCallForbidden,
    /// the rest SelectorNotAllowed.
    function test_AdvExecutingHardDeniedSelectorsNeverReachesTarget() public {
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodeWithSelector(_sel("approve(address,uint256)"), recipient, uint256(1)),
            0,
            Pattern2_BoundedAutonomy.TokenCallForbidden.selector
        );
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodeWithSelector(
                _sel("transferFrom(address,address,uint256)"),
                address(bounded),
                recipient,
                uint256(1)
            ),
            0,
            Pattern2_BoundedAutonomy.TokenCallForbidden.selector
        );
        bytes4[4] memory denied = [
            _sel("permit(address,address,uint256,uint256,uint8,bytes32,bytes32)"),
            _sel("multicall(bytes[])"),
            _sel("safeTransferFrom(address,address,uint256,uint256,bytes)"),
            _sel("send(address,uint256,bytes)")
        ];
        for (uint256 i = 0; i < denied.length; i++) {
            _expectExecuteRevert(
                address(target),
                0,
                abi.encodeWithSelector(denied[i], recipient, uint256(1)),
                0,
                Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
            );
        }
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    // ---------------------------------------------------------- unknown selector

    function test_AdvUnknownSelectorWithArgsRevertsFallbackNotReached() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            abi.encodeWithSelector(UNKNOWN, recipient, uint256(1)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.fallbackCalls(), 0);
        assertEq(target.received(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_AdvUnknownSelectorExactlyFourBytesReverts() public {
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodePacked(UNKNOWN),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.fallbackCalls(), 0);
    }

    // ----------------------------------------------------- empty calldata/native

    function test_AdvEmptyCalldataWithNativeGrantReachesReceive() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        _execute(address(target), 0.3 ether, "", 0);
        assertEq(target.receiveCalls(), 1);
        assertEq(target.fallbackCalls(), 0);
        assertEq(target.received(), 0.3 ether);
        assertEq(bounded.dailySpent(), 0.3 ether);
        assertEq(bounded.nonce(), 1);
    }

    function test_AdvEmptyCalldataWithoutNativeGrantReverts() public {
        // A granted ordinary selector does not substitute for the native grant.
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            0.3 ether,
            "",
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.receiveCalls(), 0);
        assertEq(target.received(), 0);
        assertEq(bounded.nonce(), 0);
        assertEq(address(bounded).balance, 10 ether);
    }

    function test_AdvEmptyCalldataAfterNativeGrantRevokedReverts() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        _execute(address(target), 0.1 ether, "", 0);
        bounded.setSelectorAllowed(address(target), bytes4(0), false);
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            "",
            1,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.receiveCalls(), 1);
        assertEq(bounded.nonce(), 1);
    }

    function test_AdvNativeGrantDoesNotCoverOrdinarySelector() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 0);
    }

    // ------------------------------------------------------- malformed calldata

    function test_AdvMalformedOneByteRevertsEvenWithAllGrants() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            hex"ab",
            0,
            Pattern2_BoundedAutonomy.MalformedCalldata.selector
        );
        assertEq(target.fallbackCalls(), 0);
        assertEq(target.receiveCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_AdvMalformedTwoBytesRevertsEvenWithAllGrants() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            0,
            hex"abcd",
            0,
            Pattern2_BoundedAutonomy.MalformedCalldata.selector
        );
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_AdvMalformedThreeBytesRevertsEvenWithAllGrants() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            0,
            hex"abcdef",
            0,
            Pattern2_BoundedAutonomy.MalformedCalldata.selector
        );
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    /// A truncated prefix of a granted selector is malformed, not a match.
    function test_AdvMalformedTruncatedGrantedSelectorPrefixReverts() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bytes memory ping = _pingData(1);
        bytes memory truncated = new bytes(3);
        truncated[0] = ping[0];
        truncated[1] = ping[1];
        truncated[2] = ping[2];
        _expectExecuteRevert(
            address(target),
            0,
            truncated,
            0,
            Pattern2_BoundedAutonomy.MalformedCalldata.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    // ----------------------------------------------------------- zero selector

    function test_AdvZeroSelectorExactlyFourBytesIsNotNative() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            hex"00000000",
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.fallbackCalls(), 0);
        assertEq(target.receiveCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_AdvZeroSelectorWithPayloadIsNotNative() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            abi.encodePacked(bytes4(0), uint256(1)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodePacked(bytes4(0), recipient, uint256(1)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.fallbackCalls(), 0);
        assertEq(target.received(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_AdvZeroSelectorPayloadWithoutNativeGrantAlsoReverts() public {
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodePacked(bytes4(0), uint256(1)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.fallbackCalls(), 0);
    }

    // ------------------------------------------------------------ target no code

    /// Pin: the generic path has no code-existence check. An allowlisted EOA
    /// with a selector grant receives the value; the calldata is ignored by
    /// the EVM and the native cap is still charged.
    function test_AdvTargetNoCodeGrantedSelectorPin() public {
        address eoa = makeAddr("selectorAdvEoaGranted");
        assertEq(eoa.code.length, 0);
        bounded.addTarget(eoa);
        bounded.setSelectorAllowed(eoa, SelectorAdvTarget.ping.selector, true);

        _execute(eoa, 0.4 ether, _pingData(7), 0);

        assertEq(eoa.balance, 0.4 ether);
        assertEq(bounded.dailySpent(), 0.4 ether);
        assertEq(bounded.nonce(), 1);
    }

    function test_AdvTargetNoCodeEmptyCalldataWithNativeGrant() public {
        address eoa = makeAddr("selectorAdvEoaNative");
        assertEq(eoa.code.length, 0);
        bounded.addTarget(eoa);
        bounded.setSelectorAllowed(eoa, bytes4(0), true);

        _execute(eoa, 0.2 ether, "", 0);

        assertEq(eoa.balance, 0.2 ether);
        assertEq(bounded.dailySpent(), 0.2 ether);
        assertEq(bounded.nonce(), 1);
    }

    function test_AdvTargetNoCodeWithoutGrantRevertsAndMovesNothing() public {
        address eoa = makeAddr("selectorAdvEoaUngranted");
        bounded.addTarget(eoa);
        _expectExecuteRevert(
            eoa,
            0.2 ether,
            "",
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        _expectExecuteRevert(
            eoa,
            0.2 ether,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(eoa.balance, 0);
        assertEq(bounded.nonce(), 0);
        assertEq(bounded.dailySpent(), 0);
    }

    // ------------------------------------------------------- fallback / receive

    function test_AdvFallbackOnlyUnknownSelectorWithoutGrantNotReached() public {
        SelectorAdvFallbackOnly fb = new SelectorAdvFallbackOnly();
        bounded.addTarget(address(fb));
        _expectExecuteRevert(
            address(fb),
            0.1 ether,
            abi.encodeWithSelector(UNKNOWN, uint256(1)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(fb.fallbackCalls(), 0);
        assertEq(fb.received(), 0);
    }

    /// Pin: policy is exact-selector only, so an admin who grants an unknown
    /// selector on a fallback target has authorized its fallback for that
    /// selector (with any payload and value within cap).
    function test_AdvFallbackOnlyGrantedUnknownSelectorReachesFallbackPin() public {
        SelectorAdvFallbackOnly fb = new SelectorAdvFallbackOnly();
        bounded.addTarget(address(fb));
        bounded.setSelectorAllowed(address(fb), UNKNOWN, true);

        bytes memory data = abi.encodeWithSelector(UNKNOWN, recipient, uint256(9));
        _execute(address(fb), 0.1 ether, data, 0);

        assertEq(fb.fallbackCalls(), 1);
        assertEq(fb.lastDataLength(), data.length);
        assertEq(fb.received(), 0.1 ether);
        assertEq(bounded.dailySpent(), 0.1 ether);
    }

    /// No receive() means the native (empty-calldata) grant reaches fallback.
    function test_AdvFallbackOnlyEmptyCalldataWithNativeGrantReachesFallback() public {
        SelectorAdvFallbackOnly fb = new SelectorAdvFallbackOnly();
        bounded.addTarget(address(fb));
        _expectExecuteRevert(
            address(fb),
            0.1 ether,
            "",
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        bounded.setSelectorAllowed(address(fb), bytes4(0), true);
        _execute(address(fb), 0.1 ether, "", 0);
        assertEq(fb.fallbackCalls(), 1);
        assertEq(fb.lastDataLength(), 0);
        assertEq(fb.received(), 0.1 ether);
    }

    function test_AdvReceiveOnlyEmptyCalldataNeedsNativeGrant() public {
        SelectorAdvReceiveOnly recv = new SelectorAdvReceiveOnly();
        bounded.addTarget(address(recv));
        _expectExecuteRevert(
            address(recv),
            0.1 ether,
            "",
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        bounded.setSelectorAllowed(address(recv), bytes4(0), true);
        _execute(address(recv), 0.1 ether, "", 0);
        assertEq(recv.receiveCalls(), 1);
        assertEq(recv.received(), 0.1 ether);
    }

    /// A granted selector on a receive-only target passes policy, then the
    /// call itself fails (no fallback); nonce and cap charge roll back.
    function test_AdvReceiveOnlyGrantedSelectorCallFailsAndRollsBack() public {
        SelectorAdvReceiveOnly recv = new SelectorAdvReceiveOnly();
        bounded.addTarget(address(recv));
        bounded.setSelectorAllowed(address(recv), UNKNOWN, true);
        _expectExecuteRevert(
            address(recv),
            0.1 ether,
            abi.encodeWithSelector(UNKNOWN, uint256(1)),
            0,
            Pattern1_PlannerExecutor.CallFailed.selector
        );
        assertEq(recv.receiveCalls(), 0);
        assertEq(recv.received(), 0);
        assertEq(bounded.nonce(), 0);
        assertEq(bounded.dailySpent(), 0);
    }

    // ------------------------------------------------------------ near-miss

    function test_AdvNearMissSelectorLastBitFlipReverts() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bytes4 nearMiss = SelectorAdvTarget.ping.selector ^ bytes4(0x00000001);
        assertTrue(nearMiss != SelectorAdvTarget.ping.selector);
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodePacked(nearMiss, uint256(1)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_AdvNearMissSelectorFirstByteFlipReverts() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bytes4 nearMiss = SelectorAdvTarget.ping.selector ^ bytes4(0x01000000);
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodePacked(nearMiss, uint256(1)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(target.fallbackCalls(), 0);
    }

    // ------------------------------------------------------------- non-admin

    function test_AdvNonAdminCannotGrantSelector() public {
        address stranger = makeAddr("selectorAdvStrangerGrant");
        vm.prank(stranger);
        vm.expectRevert(Pattern2_BoundedAutonomy.NotAdmin.selector);
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        assertFalse(
            bounded.allowedSelectors(address(target), SelectorAdvTarget.ping.selector)
        );
    }

    function test_AdvNonAdminCannotGrantNativeSelector() public {
        address stranger = makeAddr("selectorAdvStrangerNative");
        vm.prank(stranger);
        vm.expectRevert(Pattern2_BoundedAutonomy.NotAdmin.selector);
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        assertFalse(bounded.allowedSelectors(address(target), bytes4(0)));
    }

    function test_AdvNonAdminCannotRevokeExistingGrant() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        address stranger = makeAddr("selectorAdvStrangerRevoke");
        vm.prank(stranger);
        vm.expectRevert(Pattern2_BoundedAutonomy.NotAdmin.selector);
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, false);
        assertTrue(
            bounded.allowedSelectors(address(target), SelectorAdvTarget.ping.selector)
        );
        _execute(address(target), 0, _pingData(3), 0);
        assertEq(target.pingCalls(), 1);
    }

    /// onlyAdmin runs before the hard-deny check: a non-admin is refused as
    /// NotAdmin even for a selector nobody may grant.
    function test_AdvNonAdminHardDeniedGrantRevertsNotAdmin() public {
        address stranger = makeAddr("selectorAdvStrangerHardDenied");
        vm.prank(stranger);
        vm.expectRevert(Pattern2_BoundedAutonomy.NotAdmin.selector);
        bounded.setSelectorAllowed(address(target), _sel("approve(address,uint256)"), true);
    }

    // ------------------------------------------------------------------- pause

    function test_AdvPauseBlocksGrantedSelectorAndNativeExecute() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        bounded.emergencyStop(true);

        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.ContractPaused.selector
        );
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            "",
            0,
            Pattern2_BoundedAutonomy.ContractPaused.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(target.receiveCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    /// Pin: pause blocks execution only. The admin may still grant and revoke
    /// selectors while paused, and those changes take effect on resume.
    function test_AdvPauseAdminPolicyChangeStillWorksPin() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bounded.emergencyStop(true);

        // Grant a new selector and revoke the old one, both while paused.
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.other.selector, true);
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, false);
        assertTrue(
            bounded.allowedSelectors(address(target), SelectorAdvTarget.other.selector)
        );
        assertFalse(
            bounded.allowedSelectors(address(target), SelectorAdvTarget.ping.selector)
        );

        // Execution is still blocked while paused, even for the new grant.
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodeCall(SelectorAdvTarget.other, ()),
            0,
            Pattern2_BoundedAutonomy.ContractPaused.selector
        );

        bounded.emergencyStop(false);
        _execute(address(target), 0, abi.encodeCall(SelectorAdvTarget.other, ()), 0);
        assertEq(target.otherCalls(), 1);
        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            1,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 0);
    }

    function test_AdvPauseNonAdminStillCannotChangePolicy() public {
        bounded.emergencyStop(true);
        address stranger = makeAddr("selectorAdvStrangerPaused");
        vm.prank(stranger);
        vm.expectRevert(Pattern2_BoundedAutonomy.NotAdmin.selector);
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        assertFalse(
            bounded.allowedSelectors(address(target), SelectorAdvTarget.ping.selector)
        );
    }

    // ------------------------------------------------------ remove / re-add pin

    /// Pin: removing a target blocks execution but does not clear selector
    /// grants; re-adding revives them (native grant included) with no fresh
    /// grant transaction.
    function test_AdvRemoveReAddRevivesSelectorGrantsPin() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        _execute(address(target), 0, _pingData(1), 0);

        bounded.removeTarget(address(target));
        assertTrue(
            bounded.allowedSelectors(address(target), SelectorAdvTarget.ping.selector),
            "grant survives removal"
        );
        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            1,
            Pattern2_BoundedAutonomy.TargetNotAllowed.selector
        );
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            "",
            1,
            Pattern2_BoundedAutonomy.TargetNotAllowed.selector
        );

        bounded.addTarget(address(target));
        _execute(address(target), 0.1 ether, "", 1);
        _execute(address(target), 0, _pingData(2), 2);
        assertEq(target.receiveCalls(), 1);
        assertEq(target.pingCalls(), 2);
        assertEq(bounded.nonce(), 3);
    }

    /// The admin can revoke while the target is removed, and then re-adding
    /// does not revive the revoked grant.
    function test_AdvRevokeWhileRemovedPreventsRevivalOnReAdd() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bounded.removeTarget(address(target));
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, false);
        bounded.addTarget(address(target));

        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 0);
    }

    // ------------------------------------------------------------ replay/nonce

    function test_AdvReplaySameSignedIntentRevertsInvalidNonce() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        Pattern1_PlannerExecutor.Intent memory intent =
            _intent(address(target), 0.1 ether, _pingData(5), 0);
        bytes memory signature = _sign(intent);

        bounded.execute(intent, signature);
        vm.expectRevert(Pattern1_PlannerExecutor.InvalidNonce.selector);
        bounded.execute(intent, signature);

        assertEq(target.pingCalls(), 1, "executed once only");
        assertEq(bounded.dailySpent(), 0.1 ether, "charged once only");
        assertEq(bounded.nonce(), 1);
    }

    /// A selector refusal consumes no nonce: the very same signed intent
    /// becomes executable once the admin grants the selector.
    function test_AdvRefusedIntentNonceNotConsumedThenSucceedsAfterGrant() public {
        Pattern1_PlannerExecutor.Intent memory intent =
            _intent(address(target), 0, _pingData(5), 0);
        bytes memory signature = _sign(intent);

        vm.expectRevert(Pattern2_BoundedAutonomy.SelectorNotAllowed.selector);
        bounded.execute(intent, signature);
        assertEq(bounded.nonce(), 0);

        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bounded.execute(intent, signature);
        assertEq(target.pingCalls(), 1);
        assertEq(bounded.nonce(), 1);
    }

    function test_AdvFutureNonceGrantedSelectorReverts() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            1,
            Pattern1_PlannerExecutor.InvalidNonce.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    // --------------------------------------------------------- trailing calldata

    /// Pin: policy and the target both ignore bytes after the granted call's
    /// declared arguments.
    function test_AdvTrailingCalldataAfterGrantedCallIgnoredPin() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bytes memory data = bytes.concat(_pingData(9), hex"deadbeef", abi.encode(uint256(123)));
        _execute(address(target), 0, data, 0);
        assertEq(target.pingCalls(), 1);
        assertEq(target.lastAmount(), 9);
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.nonce(), 1);
    }

    /// Trailing bytes cannot smuggle a second (hard-denied) call: only the
    /// leading granted selector is dispatched, exactly once.
    function test_AdvTrailingCalldataCannotSmuggleHardDeniedSelector() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bytes memory smuggled = abi.encodeWithSelector(
            _sel("approve(address,uint256)"), recipient, uint256(type(uint256).max)
        );
        bytes memory data = bytes.concat(_pingData(1), smuggled);
        _execute(address(target), 0, data, 0);
        assertEq(target.pingCalls(), 1);
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.nonce(), 1);
    }

    /// Conversely, a hard-denied leading selector is refused no matter what
    /// granted-looking calldata trails behind it.
    function test_AdvHardDeniedLeadingSelectorWithGrantedTrailingCalldataReverts() public {
        bounded.setSelectorAllowed(address(target), SelectorAdvTarget.ping.selector, true);
        bytes memory data = bytes.concat(
            abi.encodeWithSelector(_sel("multicall(bytes[])"), uint256(32)),
            _pingData(1)
        );
        _expectExecuteRevert(
            address(target),
            0,
            data,
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }
}
