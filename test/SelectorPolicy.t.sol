// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../contracts/Pattern2_BoundedAutonomy.sol";

/// Generic allowlisted target with two ordinary selectors, a receive() for
/// empty calldata and a fallback() that must never be reached through the
/// native sentinel.
contract SelectorPolicyTarget {
    uint256 public pingCalls;
    uint256 public otherCalls;
    uint256 public fallbackCalls;
    uint256 public received;
    uint256 public lastAmount;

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
        received += msg.value;
    }

    fallback() external payable {
        fallbackCalls++;
        received += msg.value;
    }
}

/// Standard-shaped token with the full allowance/operator surface, so the
/// hard-denied selectors have something real to act on if they ever got through.
contract SelectorPolicyToken {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;
    mapping(address => mapping(address => bool)) public isOperator;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function increaseAllowance(address spender, uint256 added) external returns (bool) {
        allowance[msg.sender][spender] += added;
        return true;
    }

    function decreaseAllowance(address spender, uint256 subtracted) external returns (bool) {
        allowance[msg.sender][spender] -= subtracted;
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        allowance[from][msg.sender] -= amount;
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function setApprovalForAll(address operator, bool approved) external {
        isOperator[msg.sender][operator] = approved;
    }
}

/// Non-standard: succeeds, returns nothing (pre-standard token shape).
contract SelectorPolicyVoidToken {
    mapping(address => uint256) public balanceOf;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
    }
}

/// Non-standard: reports failure by return value.
contract SelectorPolicyFalseToken {
    function transfer(address, uint256) external pure returns (bool) {
        return false;
    }
}

/// Non-standard: returns a word that is neither true nor false.
contract SelectorPolicyNonBoolToken {
    function transfer(address, uint256) external pure returns (uint256) {
        return 2;
    }
}

/// Non-standard: fee-on-transfer. Returns true but delivers 90% of declared.
contract SelectorPolicyFeeToken {
    mapping(address => uint256) public balanceOf;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += (amount * 90) / 100;
        return true;
    }
}

/// Non-standard / dishonest: returns true, moves nothing.
contract SelectorPolicyNoMoveToken {
    mapping(address => uint256) public balanceOf;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address, uint256) external pure returns (bool) {
        return true;
    }
}

/// Non-standard / dishonest: returns true, moves declared + 10 extra units.
contract SelectorPolicyExtraMoveToken {
    mapping(address => uint256) public balanceOf;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        uint256 moved = amount + 10;
        balanceOf[msg.sender] -= moved;
        balanceOf[to] += moved;
        return true;
    }
}

/// Generic target that tries to re-enter execute() during its granted call.
contract SelectorPolicyReentrantTarget {
    Pattern2_BoundedAutonomy public immutable bounded;
    Pattern1_PlannerExecutor.Intent private secondIntent;
    bytes private secondSignature;
    bool public reentryAttempted;
    bool public reentrySucceeded;
    uint256 public pingCalls;

    constructor(address _bounded) {
        bounded = Pattern2_BoundedAutonomy(payable(_bounded));
    }

    function configure(
        Pattern1_PlannerExecutor.Intent memory intent,
        bytes memory signature
    ) external {
        secondIntent = intent;
        secondSignature = signature;
    }

    function ping(uint256) external payable {
        pingCalls++;
        reentryAttempted = true;
        (bool ok,) = address(bounded).call(
            abi.encodeWithSelector(bounded.execute.selector, secondIntent, secondSignature)
        );
        reentrySucceeded = ok;
    }

    receive() external payable {}
}

/// Metered token that tries to re-enter execute() inside transfer().
contract SelectorPolicyReentrantToken {
    Pattern2_BoundedAutonomy public immutable bounded;
    mapping(address => uint256) public balanceOf;
    Pattern1_PlannerExecutor.Intent private secondIntent;
    bytes private secondSignature;
    bool public reentryAttempted;
    bool public reentrySucceeded;

    constructor(address _bounded) {
        bounded = Pattern2_BoundedAutonomy(payable(_bounded));
    }

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function configure(
        Pattern1_PlannerExecutor.Intent memory intent,
        bytes memory signature
    ) external {
        secondIntent = intent;
        secondSignature = signature;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        reentryAttempted = true;
        (bool ok,) = address(bounded).call(
            abi.encodeWithSelector(bounded.execute.selector, secondIntent, secondSignature)
        );
        reentrySucceeded = ok;
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        return true;
    }
}

/// @notice Mission 6 selector policy: default-deny per (target, selector).
/// An allowlisted target no longer authorizes arbitrary calldata; empty
/// calldata needs the bytes4(0) grant; allowance/operator selectors and a
/// generic transfer grant are hard-denied; transfer stays metered-only.
contract SelectorPolicyTest is Test {
    bytes32 private constant INTENT_TYPEHASH = keccak256(
        "Intent(address target,uint256 value,bytes data,uint256 nonce,uint256 deadline)"
    );

    bytes4 private constant TRANSFER = 0xa9059cbb;
    bytes4 private constant TRANSFER_FROM = 0x23b872dd;
    bytes4 private constant APPROVE = 0x095ea7b3;
    bytes4 private constant INCREASE_ALLOWANCE = 0x39509351;
    bytes4 private constant DECREASE_ALLOWANCE = 0xa457c2d7;
    bytes4 private constant SET_APPROVAL_FOR_ALL = 0xa22cb465;

    Pattern2_BoundedAutonomy private bounded;
    SelectorPolicyTarget private target;
    address private signer;
    uint256 private signerKey;
    address private recipient;

    function setUp() public {
        (signer, signerKey) = makeAddrAndKey("selectorSigner");
        bounded = new Pattern2_BoundedAutonomy(signer, 1 ether);
        vm.deal(address(bounded), 10 ether);
        target = new SelectorPolicyTarget();
        bounded.addTarget(address(target));
        recipient = makeAddr("selectorRecipient");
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
        return abi.encodeCall(SelectorPolicyTarget.ping, (amount));
    }

    function _registeredToken(uint256 cap) internal returns (SelectorPolicyToken token) {
        token = new SelectorPolicyToken();
        token.mint(address(bounded), 1_000e18);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), cap);
    }

    // ------------------------------------------------------------ allowed path

    function test_AllowedSelectorExecutesAndChargesNativeCap() public {
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);
        assertTrue(
            bounded.allowedSelectors(address(target), SelectorPolicyTarget.ping.selector)
        );

        _execute(address(target), 0.4 ether, _pingData(7), 0);

        assertEq(target.pingCalls(), 1);
        assertEq(target.lastAmount(), 7);
        assertEq(target.received(), 0.4 ether);
        assertEq(bounded.dailySpent(), 0.4 ether, "generic value still charges native cap");
        assertEq(bounded.nonce(), 1);
    }

    /// The policy sees the selector, not the arguments: any argument is accepted
    /// for a granted selector. This is a documented limit, pinned on purpose.
    function test_AllowedSelectorAcceptsAnyArguments() public {
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);
        _execute(address(target), 0, _pingData(type(uint256).max), 0);
        assertEq(target.lastAmount(), type(uint256).max);
    }

    function test_AllowedSelectorStillBoundedByNativeCap() public {
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);
        _expectExecuteRevert(
            address(target),
            1 ether + 1,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.SpendingCapExceeded.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_SetSelectorAllowedEmitsEventAndRevocationBlocks() public {
        vm.expectEmit(true, true, false, true, address(bounded));
        emit Pattern2_BoundedAutonomy.SelectorAllowedUpdated(
            address(target), SelectorPolicyTarget.ping.selector, true
        );
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);
        _execute(address(target), 0, _pingData(1), 0);

        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, false);
        assertFalse(
            bounded.allowedSelectors(address(target), SelectorPolicyTarget.ping.selector)
        );
        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            1,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 1, "revoked selector did not run again");
        assertEq(bounded.nonce(), 1);
    }

    // ------------------------------------------------------- default-deny paths

    function test_UnregisteredSelectorOnAllowlistedTargetReverts() public {
        // Target is allowlisted in setUp, but no selector was ever granted.
        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.pingCalls(), 0);
        assertEq(bounded.nonce(), 0, "refusal consumes no nonce");
        assertEq(bounded.dailySpent(), 0);
    }

    function test_GrantIsPerTargetAndPerSelector() public {
        SelectorPolicyTarget other = new SelectorPolicyTarget();
        bounded.addTarget(address(other));
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);

        // Same selector, different target: not granted.
        _expectExecuteRevert(
            address(other),
            0,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        // Same target, different selector: not granted.
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodeCall(SelectorPolicyTarget.other, ()),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(other.pingCalls(), 0);
        assertEq(target.otherCalls(), 0);
    }

    function test_UnauthorizedTargetRevertsEvenWithSelectorGrant() public {
        SelectorPolicyTarget stranger = new SelectorPolicyTarget();
        // Pre-provisioning a grant is possible, but it never allowlists the target.
        bounded.setSelectorAllowed(address(stranger), SelectorPolicyTarget.ping.selector, true);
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

    function test_RemoveTargetBlocksDespiteSelectorGrantAndReAddRevivesIt() public {
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);
        bounded.removeTarget(address(target));
        _expectExecuteRevert(
            address(target),
            0,
            _pingData(1),
            0,
            Pattern2_BoundedAutonomy.TargetNotAllowed.selector
        );

        // Documented: selector grants survive remove/re-add (no enumeration to
        // clear them); the admin must revoke selectors explicitly.
        bounded.addTarget(address(target));
        _execute(address(target), 0, _pingData(1), 0);
        assertEq(target.pingCalls(), 1);
    }

    // ------------------------------------------------------------- native path

    function test_EmptyCalldataNeedsNativeGrant() public {
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            "",
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.received(), 0);

        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        _execute(address(target), 0.1 ether, "", 0);
        assertEq(target.received(), 0.1 ether);
        assertEq(bounded.dailySpent(), 0.1 ether);

        bounded.setSelectorAllowed(address(target), bytes4(0), false);
        _expectExecuteRevert(
            address(target),
            0.1 ether,
            "",
            1,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
    }

    /// Four zero bytes are a fallback call, not empty calldata, and must not
    /// ride on the bytes4(0) native grant.
    function test_ZeroSelectorCalldataIsNotNative() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        _expectExecuteRevert(
            address(target),
            0,
            hex"00000000",
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodePacked(hex"00000000", uint256(1)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.fallbackCalls(), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_MalformedCalldataOneToThreeBytesReverts() public {
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);

        bytes[3] memory bad = [bytes(hex"ab"), bytes(hex"abcd"), bytes(hex"abcdef")];
        for (uint256 i = 0; i < bad.length; i++) {
            _expectExecuteRevert(
                address(target),
                0,
                bad[i],
                0,
                Pattern2_BoundedAutonomy.MalformedCalldata.selector
            );
        }
        // Even a truncated prefix of a granted selector is malformed.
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
        assertEq(bounded.nonce(), 0);
        assertEq(target.pingCalls(), 0);
        assertEq(target.fallbackCalls(), 0);
    }

    // ------------------------------------------------------------ hard-denied

    function test_AdminCannotGrantHardDeniedSelectors() public {
        bytes4[6] memory denied = [
            TRANSFER,
            TRANSFER_FROM,
            APPROVE,
            INCREASE_ALLOWANCE,
            DECREASE_ALLOWANCE,
            SET_APPROVAL_FOR_ALL
        ];
        for (uint256 i = 0; i < denied.length; i++) {
            vm.expectRevert(Pattern2_BoundedAutonomy.SelectorHardDenied.selector);
            bounded.setSelectorAllowed(address(target), denied[i], true);
            assertFalse(bounded.allowedSelectors(address(target), denied[i]));
            // Revoking a hard-denied selector is a harmless no-op.
            bounded.setSelectorAllowed(address(target), denied[i], false);
        }
    }

    function test_ApproveAndTransferFromRevertAndCreateNoAllowance() public {
        SelectorPolicyToken token = _registeredToken(100e18);
        address thief = makeAddr("selectorThief");

        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.approve, (thief, 1_000e18)),
            0,
            Pattern2_BoundedAutonomy.TokenCallForbidden.selector
        );
        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.increaseAllowance, (thief, 1e18)),
            0,
            Pattern2_BoundedAutonomy.TokenCallForbidden.selector
        );
        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(
                SelectorPolicyToken.transferFrom, (address(bounded), thief, 1e18)
            ),
            0,
            Pattern2_BoundedAutonomy.TokenCallForbidden.selector
        );

        assertEq(token.allowance(address(bounded), thief), 0);
        assertEq(token.balanceOf(address(bounded)), 1_000e18);
        assertEq(bounded.nonce(), 0);
    }

    function test_DecreaseAllowanceAndSetApprovalForAllRevert() public {
        SelectorPolicyToken token = _registeredToken(100e18);
        address operator = makeAddr("selectorOperator");
        // Pre-existing allowance state: decreaseAllowance must still be refused
        // as a direct call, and no operator approval may be created.
        vm.prank(address(bounded));
        token.approve(operator, 50e18);

        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.decreaseAllowance, (operator, 1e18)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.setApprovalForAll, (operator, true)),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );

        assertEq(token.allowance(address(bounded), operator), 50e18, "unchanged");
        assertFalse(token.isOperator(address(bounded), operator));
        assertEq(bounded.nonce(), 0);
    }

    /// Hard-denied selectors are refused on any allowlisted target, not only on
    /// registered tokens.
    function test_HardDeniedSelectorsRevertOnGenericTargetToo() public {
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodeWithSelector(APPROVE, recipient, uint256(1)),
            0,
            Pattern2_BoundedAutonomy.TokenCallForbidden.selector
        );
        _expectExecuteRevert(
            address(target),
            0,
            abi.encodeWithSelector(SET_APPROVAL_FOR_ALL, recipient, true),
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(target.fallbackCalls(), 0);
    }

    // ------------------------------------------------------------ metered path

    function test_MeteredTransferWorksWithoutSelectorGrant() public {
        SelectorPolicyToken token = _registeredToken(100e18);
        assertFalse(bounded.allowedSelectors(address(token), TRANSFER));

        _execute(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.transfer, (recipient, 40e18)),
            0
        );
        assertEq(token.balanceOf(recipient), 40e18);
        assertEq(bounded.tokenSpentToday(address(token)), 40e18);
        assertEq(bounded.dailySpent(), 0, "native counter untouched");
    }

    /// transfer cannot be turned into a generic, uncapped call: no grant is
    /// possible, an unregistered token is refused, and the cap still binds.
    function test_TransferIsMeteredOnlyAndCannotBypassCap() public {
        SelectorPolicyToken unregistered = new SelectorPolicyToken();
        unregistered.mint(address(bounded), 1_000e18);
        bounded.addTarget(address(unregistered));

        vm.expectRevert(Pattern2_BoundedAutonomy.SelectorHardDenied.selector);
        bounded.setSelectorAllowed(address(unregistered), TRANSFER, true);

        _expectExecuteRevert(
            address(unregistered),
            0,
            abi.encodeCall(SelectorPolicyToken.transfer, (recipient, 1e18)),
            0,
            Pattern2_BoundedAutonomy.TokenNotRegistered.selector
        );

        SelectorPolicyToken token = _registeredToken(10e18);
        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.transfer, (recipient, 11e18)),
            0,
            Pattern2_BoundedAutonomy.TokenCapExceeded.selector
        );
        assertEq(token.balanceOf(recipient), 0);
        assertEq(bounded.nonce(), 0);
    }

    // ------------------------------------------------------- admin / pause gates

    function test_NonAdminCannotSetSelectorAllowed() public {
        address stranger = makeAddr("selectorStranger");
        vm.prank(stranger);
        vm.expectRevert(Pattern2_BoundedAutonomy.NotAdmin.selector);
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);

        vm.prank(stranger);
        vm.expectRevert(Pattern2_BoundedAutonomy.NotAdmin.selector);
        bounded.setSelectorAllowed(address(target), bytes4(0), true);

        assertFalse(
            bounded.allowedSelectors(address(target), SelectorPolicyTarget.ping.selector)
        );
    }

    function test_SetSelectorAllowedRejectsZeroTarget() public {
        vm.expectRevert(Pattern2_BoundedAutonomy.InvalidTarget.selector);
        bounded.setSelectorAllowed(address(0), SelectorPolicyTarget.ping.selector, true);
    }

    function test_PauseBlocksGrantedSelectorNativeAndMetered() public {
        bounded.setSelectorAllowed(address(target), SelectorPolicyTarget.ping.selector, true);
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        SelectorPolicyToken token = _registeredToken(100e18);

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
        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.transfer, (recipient, 1e18)),
            0,
            Pattern2_BoundedAutonomy.ContractPaused.selector
        );
        assertEq(bounded.nonce(), 0);
        assertEq(target.pingCalls(), 0);

        // The same signed intents remain usable after resume (nonce untouched).
        bounded.emergencyStop(false);
        _execute(address(target), 0, _pingData(1), 0);
        assertEq(target.pingCalls(), 1);
    }

    // -------------------------------------------------------------- reentrancy

    function test_ReentrancyThroughGrantedSelectorFails() public {
        SelectorPolicyReentrantTarget evil = new SelectorPolicyReentrantTarget(address(bounded));
        bounded.addTarget(address(evil));
        bounded.setSelectorAllowed(
            address(evil), SelectorPolicyReentrantTarget.ping.selector, true
        );

        Pattern1_PlannerExecutor.Intent memory second =
            _intent(address(evil), 0.6 ether, _pingData(2), 1);
        evil.configure(second, _sign(second));

        _execute(address(evil), 0.6 ether, _pingData(1), 0);

        assertTrue(evil.reentryAttempted());
        assertFalse(evil.reentrySucceeded(), "nonReentrant blocks the inner execute");
        assertEq(evil.pingCalls(), 1, "only the outer call ran");
        assertEq(bounded.nonce(), 1);
        assertEq(bounded.dailySpent(), 0.6 ether, "charged once, not twice");
    }

    function test_ReentrancyThroughMeteredTokenFails() public {
        SelectorPolicyReentrantToken token =
            new SelectorPolicyReentrantToken(address(bounded));
        token.mint(address(bounded), 1_000e18);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), 100e18);

        Pattern1_PlannerExecutor.Intent memory second = _intent(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyReentrantToken.transfer, (recipient, 40e18)),
            1
        );
        token.configure(second, _sign(second));

        _execute(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyReentrantToken.transfer, (recipient, 40e18)),
            0
        );

        assertTrue(token.reentryAttempted());
        assertFalse(token.reentrySucceeded());
        assertEq(token.balanceOf(recipient), 40e18, "paid once");
        assertEq(bounded.tokenSpentToday(address(token)), 40e18, "charged once");
        assertEq(bounded.nonce(), 1);
    }

    // ------------------------------------------------------ non-standard ERC-20

    function test_NonStandardVoidReturnTokenRevertsAndRollsBack() public {
        SelectorPolicyVoidToken token = new SelectorPolicyVoidToken();
        token.mint(address(bounded), 100e18);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), 100e18);

        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeWithSelector(TRANSFER, recipient, uint256(1e18)),
            0,
            Pattern2_BoundedAutonomy.TokenTransferFailed.selector
        );
        assertEq(token.balanceOf(address(bounded)), 100e18, "move rolled back");
        assertEq(token.balanceOf(recipient), 0);
        assertEq(bounded.tokenSpentToday(address(token)), 0);
        assertEq(bounded.nonce(), 0);
    }

    function test_NonStandardFalseAndNonBoolReturnTokensRevert() public {
        SelectorPolicyFalseToken falseToken = new SelectorPolicyFalseToken();
        bounded.addTarget(address(falseToken));
        bounded.addMeteredToken(address(falseToken), 100e18);
        _expectExecuteRevert(
            address(falseToken),
            0,
            abi.encodeWithSelector(TRANSFER, recipient, uint256(1e18)),
            0,
            Pattern2_BoundedAutonomy.TokenTransferFailed.selector
        );

        SelectorPolicyNonBoolToken nonBool = new SelectorPolicyNonBoolToken();
        bounded.addTarget(address(nonBool));
        bounded.addMeteredToken(address(nonBool), 100e18);
        _expectExecuteRevert(
            address(nonBool),
            0,
            abi.encodeWithSelector(TRANSFER, recipient, uint256(1e18)),
            0,
            Pattern2_BoundedAutonomy.TokenTransferFailed.selector
        );
        assertEq(bounded.nonce(), 0);
    }

    /// Fee-on-transfer: the declared amount is charged (conservative), even
    /// though the recipient receives less. The cap bounds declared outflow,
    /// not received amount.
    function test_FeeOnTransferTokenChargedDeclaredAmount() public {
        SelectorPolicyFeeToken token = new SelectorPolicyFeeToken();
        token.mint(address(bounded), 1_000e18);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), 100e18);

        _execute(
            address(token), 0, abi.encodeWithSelector(TRANSFER, recipient, uint256(100e18)), 0
        );
        assertEq(token.balanceOf(recipient), 90e18, "fee taken by the token");
        assertEq(bounded.tokenSpentToday(address(token)), 100e18, "declared charged");
    }

    /// Mock limit, pinned: a token that returns true but moves nothing is
    /// charged as if it paid. Registration is an admin trust decision; the
    /// metered path verifies the return word, not balance deltas.
    function test_NoMoveTokenIsChargedDespiteMovingNothing() public {
        SelectorPolicyNoMoveToken token = new SelectorPolicyNoMoveToken();
        token.mint(address(bounded), 1_000e18);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), 100e18);

        _execute(
            address(token), 0, abi.encodeWithSelector(TRANSFER, recipient, uint256(40e18)), 0
        );
        assertEq(token.balanceOf(recipient), 0, "nothing actually moved");
        assertEq(bounded.tokenSpentToday(address(token)), 40e18, "still charged");
    }

    /// Mock limit, pinned: a token that moves more than declared is charged
    /// only the declared amount. Balance-delta accounting is not implemented.
    function test_ExtraMoveTokenChargedOnlyDeclaredAmount() public {
        SelectorPolicyExtraMoveToken token = new SelectorPolicyExtraMoveToken();
        token.mint(address(bounded), 1_000);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), 100);

        _execute(address(token), 0, abi.encodeWithSelector(TRANSFER, recipient, uint256(40)), 0);
        assertEq(token.balanceOf(recipient), 50, "moved declared + 10");
        assertEq(bounded.tokenSpentToday(address(token)), 40, "only declared charged");
    }

    // --------------------------------------------------------------- UTC reset

    /// Both budgets are UTC calendar days (block.timestamp / 1 days): spending
    /// the full caps at 23:59:59 and again at 00:00:00 next day is allowed,
    /// and selector grants persist across the boundary.
    function test_UtcDayResetRestoresNativeAndTokenCaps() public {
        vm.warp(86_399); // day 0, 23:59:59 UTC
        bounded.setSelectorAllowed(address(target), bytes4(0), true);
        SelectorPolicyToken token = _registeredToken(100e18);

        _execute(address(target), 1 ether, "", 0);
        _execute(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.transfer, (recipient, 100e18)),
            1
        );
        assertEq(bounded.dailySpent(), 1 ether);
        assertEq(bounded.tokenSpentToday(address(token)), 100e18);

        // Same UTC day: both caps are exhausted.
        _expectExecuteRevert(
            address(target),
            1,
            "",
            2,
            Pattern2_BoundedAutonomy.SpendingCapExceeded.selector
        );
        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.transfer, (recipient, uint256(1))),
            2,
            Pattern2_BoundedAutonomy.TokenCapExceeded.selector
        );

        vm.warp(86_400); // day 1, 00:00:00 UTC
        _execute(address(target), 1 ether, "", 2);
        _execute(
            address(token),
            0,
            abi.encodeCall(SelectorPolicyToken.transfer, (recipient, 100e18)),
            3
        );
        assertEq(bounded.dailySpent(), 1 ether, "new day, not accumulated");
        assertEq(bounded.lastSpendingResetDay(), 1);
        assertEq(bounded.tokenSpentToday(address(token)), 100e18);
        assertEq(bounded.lastTokenResetDay(address(token)), 1);
        assertTrue(bounded.allowedSelectors(address(target), bytes4(0)), "grant persists");
        assertEq(target.received(), 2 ether);
        assertEq(token.balanceOf(recipient), 200e18);
    }
}
