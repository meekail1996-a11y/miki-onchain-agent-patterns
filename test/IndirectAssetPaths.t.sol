// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../contracts/Pattern2_BoundedAutonomy.sol";

/// @notice Mission 6.1 (reconstructed): indirect asset paths — the honest
/// boundary of the selector policy + metered-token caps.
///
/// These tests PIN LIMITATIONS, they do not bless them. Pattern2 sees only
/// the direct call: (target, selector, native value), plus the declared
/// amount of a direct metered `transfer`. It does NOT see:
///   * allowances / operator approvals that already exist on a token
///     (whoever holds one can pull directly, paused or not, uncounted);
///   * what a granted selector does internally (nested calls, callbacks,
///     hooks, pulls against a pre-existing allowance);
///   * balances held by other contracts (vaults, ETH vaults, proxies,
///     WETH backing) that a granted selector can release;
///   * non-standard debit selectors on the token itself (`burn`, a
///     `move`-style alias) that are not on the hard-denied list;
///   * logic changes behind a proxy: the grant binds (proxy, selector),
///     not the implementation behind it.
///
/// Operational consequence: granting a selector is trusting that contract's
/// full internal behaviour, and pre-existing allowances must be revoked on
/// the token itself — pause, caps and target removal do not touch them.
/// Every "uncounted" assertion below (`tokenSpentToday == 0` /
/// `dailySpent == 0` while assets move) is the documented boundary.

interface IIAPToken {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
    function balanceOf(address account) external view returns (uint256);
}

/// Standard-shaped token, plus the surfaces the policy cannot enumerate:
/// an optional transfer fee, an operator approval, and two non-standard
/// debit selectors (`burn`, `move`) that are not hard-denied.
contract IAPToken {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;
    mapping(address => mapping(address => bool)) public isOperator;
    uint256 public totalSupply;
    uint256 public feeBps; // 0 by default; 1000 = 10% fee-on-transfer

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
        totalSupply += amount;
    }

    function setFeeBps(uint256 bps) external {
        feeBps = bps;
    }

    function _deliver(address from, address to, uint256 amount) internal {
        uint256 fee = (amount * feeBps) / 10_000;
        balanceOf[from] -= amount; // sender always debited the full amount
        balanceOf[to] += amount - fee;
        totalSupply -= fee;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        _deliver(msg.sender, to, amount);
        return true;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        allowance[from][msg.sender] -= amount;
        _deliver(from, to, amount);
        return true;
    }

    function setApprovalForAll(address operator, bool approved) external {
        isOperator[msg.sender][operator] = approved;
    }

    /// Operator surface: callable directly by a pre-approved operator.
    function operatorTransfer(address from, address to, uint256 amount) external {
        require(isOperator[from][msg.sender], "not operator");
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
    }

    /// Non-standard debit selector #1: destroys the caller's own balance.
    function burn(uint256 amount) external {
        balanceOf[msg.sender] -= amount;
        totalSupply -= amount;
    }

    /// Non-standard debit selector #2: `transfer` under another name.
    function move(address to, uint256 amount) external returns (bool) {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        return true;
    }
}

/// Wrapper/router-style puller. `pull` spends the caller's allowance;
/// `pullFrom` takes the source as an argument (the nested-call shape).
contract IAPWrapper {
    error PullThenRevert();

    function pull(address token, address to, uint256 amount) external {
        require(IIAPToken(token).transferFrom(msg.sender, to, amount), "pull failed");
    }

    function pullFrom(address token, address from, address to, uint256 amount) external {
        require(IIAPToken(token).transferFrom(from, to, amount), "pullFrom failed");
    }

    /// Moves tokens, then reverts: the whole intent must roll back.
    function pullThenRevert(address token, address to, uint256 amount) external {
        require(IIAPToken(token).transferFrom(msg.sender, to, amount), "pull failed");
        revert PullThenRevert();
    }
}

/// Outer contract whose granted selector delegates to an inner puller.
/// Pattern2 checks only this contract + `run`; the inner contract is never
/// allowlist-checked and the token pull happens two calls deep.
contract IAPNestedCaller {
    function run(address inner, address token, address from, address to, uint256 amount)
        external
    {
        IAPWrapper(inner).pullFrom(token, from, to, amount);
    }
}

/// DEX-router shape: pulls tokenIn against the caller's allowance and pays
/// tokenOut from its own inventory.
contract IAPRouter {
    function swap(
        address tokenIn,
        uint256 amountIn,
        address tokenOut,
        uint256 amountOut,
        address to
    ) external {
        require(
            IIAPToken(tokenIn).transferFrom(msg.sender, address(this), amountIn),
            "swap pull failed"
        );
        require(IIAPToken(tokenOut).transfer(to, amountOut), "swap payout failed");
    }
}

/// Vault shape: `deposit` pulls against allowance; `redeem` releases
/// vault-held underlying against the caller's share balance, to any
/// recipient named in the arguments. No allowance involved in `redeem`.
contract IAPVault {
    IIAPToken public immutable token;
    mapping(address => uint256) public shares;

    constructor(address _token) {
        token = IIAPToken(_token);
    }

    /// Mock setup only: stands in for a deposit made before this test.
    function creditShares(address user, uint256 amount) external {
        shares[user] += amount;
    }

    function deposit(address depositToken, uint256 amount) external {
        require(
            IIAPToken(depositToken).transferFrom(msg.sender, address(this), amount),
            "deposit pull failed"
        );
        shares[msg.sender] += amount;
    }

    function redeem(uint256 amount, address to) external {
        shares[msg.sender] -= amount;
        require(token.transfer(to, amount), "redeem payout failed");
    }
}

interface IIAPHook {
    function onTransfer(address from, address to, uint256 amount) external;
}

/// ERC-777-style hook: on every transfer it pulls an EXTRA amount from the
/// sender against a pre-existing allowance. The metered path counts only
/// the declared transfer amount.
contract IAPHook {
    address public immutable token;
    address public immutable extraRecipient;
    uint256 public immutable extraAmount;

    constructor(address _token, address _extraRecipient, uint256 _extraAmount) {
        token = _token;
        extraRecipient = _extraRecipient;
        extraAmount = _extraAmount;
    }

    function onTransfer(address from, address, uint256) external {
        require(
            IIAPToken(token).transferFrom(from, extraRecipient, extraAmount),
            "hook pull failed"
        );
    }
}

/// Token that invokes a hook inside `transfer` (not `transferFrom`, so the
/// hook's own pull does not recurse).
contract IAPHookToken {
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;
    address public hook;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function setHook(address _hook) external {
        hook = _hook;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        allowance[from][msg.sender] -= amount;
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        if (hook != address(0)) {
            IIAPHook(hook).onTransfer(msg.sender, to, amount);
        }
        return true;
    }
}

/// WETH-like: ETH-backed token balance. `withdraw` converts back to ETH
/// for the caller; `withdrawTo` sends the ETH straight to a third party.
contract IAPWETH {
    mapping(address => uint256) public balanceOf;

    function deposit() external payable {
        balanceOf[msg.sender] += msg.value;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function withdraw(uint256 amount) external {
        balanceOf[msg.sender] -= amount;
        (bool ok,) = msg.sender.call{value: amount}("");
        require(ok, "withdraw ETH failed");
    }

    function withdrawTo(address to, uint256 amount) external {
        balanceOf[msg.sender] -= amount;
        (bool ok,) = to.call{value: amount}("");
        require(ok, "withdrawTo ETH failed");
    }

    receive() external payable {}
}

/// Contract holding its own ETH; a granted `release` sends it anywhere.
contract IAPEthVault {
    function release(address to, uint256 amount) external {
        (bool ok,) = to.call{value: amount}("");
        require(ok, "release failed");
    }

    receive() external payable {}
}

/// Forwarder that tops up the intent's native value from its own balance:
/// only `msg.value` is charged to the native cap, the top-up is invisible.
contract IAPForwarder {
    uint256 public immutable topUp;

    constructor(uint256 _topUp) {
        topUp = _topUp;
    }

    function forwardWithTopUp(address to) external payable {
        (bool ok,) = to.call{value: msg.value + topUp}("");
        require(ok, "forward failed");
    }

    receive() external payable {}
}

/// Minimal upgradeable proxy. The selector grant binds this address; the
/// implementation behind it can change without touching the grant.
contract IAPProxy {
    address public implementation;
    address public immutable proxyAdmin;

    constructor(address _implementation) {
        implementation = _implementation;
        proxyAdmin = msg.sender;
    }

    function upgradeTo(address newImplementation) external {
        require(msg.sender == proxyAdmin, "not proxy admin");
        implementation = newImplementation;
    }

    fallback() external payable {
        address impl = implementation;
        assembly {
            calldatacopy(0, 0, calldatasize())
            let ok := delegatecall(gas(), impl, 0, calldatasize(), 0, 0)
            returndatacopy(0, 0, returndatasize())
            switch ok
            case 0 { revert(0, returndatasize()) }
            default { return(0, returndatasize()) }
        }
    }
}

/// Benign implementation: `act` does nothing.
contract IAPProxyImplV1 {
    function act(address, uint256) external {}
}

/// Upgraded implementation: the SAME `act(address,uint256)` selector now
/// transfers proxy-held tokens to an arbitrary recipient.
contract IAPProxyImplV2 {
    address public immutable token;

    constructor(address _token) {
        token = _token;
    }

    function act(address to, uint256 amount) external {
        require(IIAPToken(token).transfer(to, amount), "act transfer failed");
    }
}

contract IndirectAssetPathsTest is Test {
    bytes32 private constant INTENT_TYPEHASH = keccak256(
        "Intent(address target,uint256 value,bytes data,uint256 nonce,uint256 deadline)"
    );

    Pattern2_BoundedAutonomy private bounded;
    address private signer;
    uint256 private signerKey;
    address private recipient;
    address private spender;

    function setUp() public {
        (signer, signerKey) = makeAddrAndKey("iapSigner");
        bounded = new Pattern2_BoundedAutonomy(signer, 1 ether); // native cap 1 ETH/day
        vm.deal(address(bounded), 10 ether);
        recipient = makeAddr("iapRecipient");
        spender = makeAddr("iapSpender");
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

    /// Registered metered token: bounded holds 1000, daily cap 100 unless
    /// stated otherwise. Indirect moves below use 500 = 5x the cap.
    function _registeredToken(uint256 cap) internal returns (IAPToken token) {
        token = new IAPToken();
        token.mint(address(bounded), 1_000);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), cap);
    }

    function _allowAndGrant(address target, bytes4 selector) internal {
        bounded.addTarget(target);
        bounded.setSelectorAllowed(target, selector, true);
    }

    /// Stands in for an allowance granted before the policy existed (or by
    /// some other path): Pattern2 can never create one, and cannot revoke
    /// one either.
    function _preExistingAllowance(IAPToken token, address who, uint256 amount) internal {
        vm.prank(address(bounded));
        token.approve(who, amount);
    }

    // ------------------------------------------- pre-existing allowance pulls

    /// Boundary: a pre-existing allowance is spent directly on the token.
    /// No intent, no nonce, no cap accounting — 500 moves against a cap
    /// of 100 and `tokenSpentToday` stays 0.
    function test_PreExistingAllowancePullExceedsCapUncounted() public {
        IAPToken token = _registeredToken(100);
        _preExistingAllowance(token, spender, 500);

        vm.prank(spender);
        token.transferFrom(address(bounded), recipient, 500);

        assertEq(token.balanceOf(recipient), 500);
        assertEq(token.balanceOf(address(bounded)), 500);
        assertEq(bounded.tokenSpentToday(address(token)), 0, "allowance pull uncounted");
        assertEq(bounded.nonce(), 0, "no intent was involved");
    }

    /// Boundary: `emergencyStop` pauses `execute`, not the token. The same
    /// allowance pull succeeds while paused, even as a metered intent is
    /// refused.
    function test_PreExistingAllowancePullWorksWhilePaused() public {
        IAPToken token = _registeredToken(100);
        _preExistingAllowance(token, spender, 500);

        bounded.emergencyStop(true);
        vm.prank(spender);
        token.transferFrom(address(bounded), recipient, 500);

        assertEq(token.balanceOf(recipient), 500, "pulled while paused");
        assertTrue(bounded.paused());
        assertEq(bounded.tokenSpentToday(address(token)), 0);

        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(IAPToken.transfer, (recipient, 1)),
            0,
            Pattern2_BoundedAutonomy.ContractPaused.selector
        );
    }

    /// Boundary: zeroing the token cap stops the metered path only. It does
    /// not revoke allowances already sitting on the token.
    function test_ZeroTokenCapDoesNotRevokePreExistingAllowance() public {
        IAPToken token = _registeredToken(100);
        _preExistingAllowance(token, spender, 500);
        bounded.setTokenCap(address(token), 0);

        _expectExecuteRevert(
            address(token),
            0,
            abi.encodeCall(IAPToken.transfer, (recipient, 1)),
            0,
            Pattern2_BoundedAutonomy.TokenCapExceeded.selector
        );

        vm.prank(spender);
        token.transferFrom(address(bounded), recipient, 500);
        assertEq(token.balanceOf(recipient), 500, "allowance survived cap=0");
        assertEq(bounded.tokenSpentToday(address(token)), 0);
    }

    /// Boundary: same for a pre-existing operator approval — the operator
    /// moves funds directly, uncounted, without any intent.
    function test_PreExistingOperatorApprovalMovesUncounted() public {
        IAPToken token = _registeredToken(100);
        vm.prank(address(bounded));
        token.setApprovalForAll(spender, true);

        vm.prank(spender);
        token.operatorTransfer(address(bounded), recipient, 500);

        assertEq(token.balanceOf(recipient), 500);
        assertEq(bounded.tokenSpentToday(address(token)), 0, "operator move uncounted");
        assertEq(bounded.nonce(), 0);
    }

    // --------------------------------- granted selector, internal token moves

    /// Boundary: granting `pull` on a wrapper authorizes whatever it does
    /// internally — here, spending bounded's pre-existing allowance to the
    /// wrapper. 500 moves, cap is 100, nothing is counted.
    function test_WrapperGrantedSelectorPullsViaAllowanceUncounted() public {
        IAPToken token = _registeredToken(100);
        IAPWrapper wrapper = new IAPWrapper();
        _preExistingAllowance(token, address(wrapper), 500);
        assertFalse(bounded.isHardDeniedSelector(IAPWrapper.pull.selector));
        _allowAndGrant(address(wrapper), IAPWrapper.pull.selector);

        _execute(
            address(wrapper),
            0,
            abi.encodeCall(IAPWrapper.pull, (address(token), recipient, 500)),
            0
        );

        assertEq(token.balanceOf(recipient), 500);
        assertEq(token.allowance(address(bounded), address(wrapper)), 0);
        assertEq(bounded.tokenSpentToday(address(token)), 0, "wrapper pull uncounted");
        assertEq(bounded.dailySpent(), 0);
        assertEq(bounded.nonce(), 1, "only the outer intent was seen");
    }

    /// Boundary: a granted router `swap` pulls 500 tokenIn against
    /// allowance and pays 450 tokenOut from router inventory. Neither
    /// token's metered counter moves, though both are registered.
    function test_RouterGrantedSwapPullsAndPaysUncounted() public {
        IAPToken tokenIn = _registeredToken(100);
        IAPToken tokenOut = new IAPToken();
        bounded.addTarget(address(tokenOut));
        bounded.addMeteredToken(address(tokenOut), 100);
        IAPRouter router = new IAPRouter();
        tokenOut.mint(address(router), 1_000);
        _preExistingAllowance(tokenIn, address(router), 500);
        _allowAndGrant(address(router), IAPRouter.swap.selector);

        _execute(
            address(router),
            0,
            abi.encodeCall(
                IAPRouter.swap, (address(tokenIn), 500, address(tokenOut), 450, recipient)
            ),
            0
        );

        assertEq(tokenIn.balanceOf(address(router)), 500);
        assertEq(tokenOut.balanceOf(recipient), 450);
        assertEq(bounded.tokenSpentToday(address(tokenIn)), 0, "swap pull uncounted");
        assertEq(bounded.tokenSpentToday(address(tokenOut)), 0, "swap payout uncounted");
    }

    /// Boundary: a granted vault `deposit` pulls 500 against allowance.
    /// The deposit is an asset move out of bounded; the meter never sees it.
    function test_VaultGrantedDepositPullsViaAllowanceUncounted() public {
        IAPToken token = _registeredToken(100);
        IAPVault vault = new IAPVault(address(token));
        _preExistingAllowance(token, address(vault), 500);
        _allowAndGrant(address(vault), IAPVault.deposit.selector);

        _execute(
            address(vault),
            0,
            abi.encodeCall(IAPVault.deposit, (address(token), 500)),
            0
        );

        assertEq(token.balanceOf(address(vault)), 500);
        assertEq(vault.shares(address(bounded)), 500);
        assertEq(bounded.tokenSpentToday(address(token)), 0, "vault deposit uncounted");
    }

    /// Boundary: a granted vault `redeem` needs no allowance at all — it
    /// releases vault-held underlying to an arbitrary recipient named in
    /// the arguments. Arguments are not policy-checked.
    function test_VaultGrantedRedeemReleasesVaultHeldTokensUncounted() public {
        IAPToken token = _registeredToken(100);
        IAPVault vault = new IAPVault(address(token));
        token.mint(address(vault), 1_000); // pre-existing vault holdings
        vault.creditShares(address(bounded), 500); // pre-existing deposit
        assertEq(token.allowance(address(bounded), address(vault)), 0, "no allowance");
        _allowAndGrant(address(vault), IAPVault.redeem.selector);

        _execute(
            address(vault), 0, abi.encodeCall(IAPVault.redeem, (500, recipient)), 0
        );

        assertEq(token.balanceOf(recipient), 500);
        assertEq(vault.shares(address(bounded)), 0);
        assertEq(bounded.tokenSpentToday(address(token)), 0, "redeem uncounted");
    }

    /// Boundary: nested calls. Only the outer (target, selector) is
    /// checked; the inner puller is not even allowlisted, and the token
    /// pull happens two calls deep against its allowance.
    function test_NestedTwoLevelCallPullsUncounted() public {
        IAPToken token = _registeredToken(100);
        IAPWrapper inner = new IAPWrapper();
        IAPNestedCaller outer = new IAPNestedCaller();
        _preExistingAllowance(token, address(inner), 500);
        _allowAndGrant(address(outer), IAPNestedCaller.run.selector);
        assertFalse(bounded.allowedTargets(address(inner)), "inner never checked");

        _execute(
            address(outer),
            0,
            abi.encodeCall(
                IAPNestedCaller.run,
                (address(inner), address(token), address(bounded), recipient, 500)
            ),
            0
        );

        assertEq(token.balanceOf(recipient), 500);
        assertEq(bounded.tokenSpentToday(address(token)), 0, "nested pull uncounted");
        assertEq(bounded.nonce(), 1);
    }

    // ------------------------------------------------------- callbacks / hooks

    /// Boundary: a hook inside `transfer` debits EXTRA funds during a
    /// metered transfer. The declared 40 is counted; the hook's extra 200
    /// (pulled against its own pre-existing allowance) is not, so bounded
    /// loses 240 against a daily cap of 100.
    function test_CallbackHookExtraDebitOnMeteredTransferUncounted() public {
        IAPHookToken token = new IAPHookToken();
        token.mint(address(bounded), 1_000);
        bounded.addTarget(address(token));
        bounded.addMeteredToken(address(token), 100);
        address extraRecipient = makeAddr("iapHookRecipient");
        IAPHook hook = new IAPHook(address(token), extraRecipient, 200);
        token.setHook(address(hook));
        vm.prank(address(bounded));
        token.approve(address(hook), 200);

        _execute(
            address(token),
            0,
            abi.encodeWithSelector(IAPToken.transfer.selector, recipient, uint256(40)),
            0
        );

        assertEq(token.balanceOf(recipient), 40, "declared amount delivered");
        assertEq(token.balanceOf(extraRecipient), 200, "hook pulled extra");
        assertEq(token.balanceOf(address(bounded)), 760, "total debit 240 > cap 100");
        assertEq(bounded.tokenSpentToday(address(token)), 40, "only declared counted");
    }

    // --------------------------------------------------------- fee-on-transfer

    /// Conservative metering, direct path: the DECLARED amount is charged
    /// even though the recipient receives 90%. The cap bounds declared
    /// outflow from bounded (debited in full), not amount received.
    function test_FeeOnTransferDirectMeteredChargesDeclaredAmount() public {
        IAPToken token = _registeredToken(100);
        token.setFeeBps(1_000); // 10%

        _execute(
            address(token), 0, abi.encodeCall(IAPToken.transfer, (recipient, 100)), 0
        );

        assertEq(token.balanceOf(recipient), 90, "fee taken");
        assertEq(token.balanceOf(address(bounded)), 900, "debited in full");
        assertEq(bounded.tokenSpentToday(address(token)), 100, "declared charged");
    }

    /// Boundary: the same fee token pulled indirectly is not metered at
    /// all — 500 declared, 450 delivered, counter stays 0.
    function test_FeeOnTransferIndirectPullUncounted() public {
        IAPToken token = _registeredToken(100);
        token.setFeeBps(1_000);
        IAPWrapper wrapper = new IAPWrapper();
        _preExistingAllowance(token, address(wrapper), 500);
        _allowAndGrant(address(wrapper), IAPWrapper.pull.selector);

        _execute(
            address(wrapper),
            0,
            abi.encodeCall(IAPWrapper.pull, (address(token), recipient, 500)),
            0
        );

        assertEq(token.balanceOf(recipient), 450, "fee taken on indirect pull");
        assertEq(token.balanceOf(address(bounded)), 500, "debited in full");
        assertEq(bounded.tokenSpentToday(address(token)), 0, "indirect fee pull uncounted");
    }

    // ------------------------------------------- debit selectors on the token

    /// Boundary: `burn(uint256)` is not hard-denied. Granted on the token
    /// itself, it destroys 500 of bounded's balance (5x cap), uncounted.
    /// The hard-deny list cannot enumerate every debit selector.
    function test_BurnSelectorOnTokenDestroysBalanceUncounted() public {
        IAPToken token = _registeredToken(100);
        assertFalse(bounded.isHardDeniedSelector(IAPToken.burn.selector));
        bounded.setSelectorAllowed(address(token), IAPToken.burn.selector, true);

        _execute(address(token), 0, abi.encodeCall(IAPToken.burn, (500)), 0);

        assertEq(token.balanceOf(address(bounded)), 500);
        assertEq(token.totalSupply(), 500, "500 destroyed");
        assertEq(bounded.tokenSpentToday(address(token)), 0, "burn uncounted");
    }

    /// Boundary: a `move(address,uint256)` alias is `transfer` under
    /// another selector. Granted, it pays out 500 uncounted — the metered
    /// path only recognises the canonical transfer selector.
    function test_MoveAliasSelectorOnTokenPaysOutUncounted() public {
        IAPToken token = _registeredToken(100);
        assertTrue(IAPToken.move.selector != IAPToken.transfer.selector);
        assertFalse(bounded.isHardDeniedSelector(IAPToken.move.selector));
        bounded.setSelectorAllowed(address(token), IAPToken.move.selector, true);

        _execute(
            address(token), 0, abi.encodeCall(IAPToken.move, (recipient, 500)), 0
        );

        assertEq(token.balanceOf(recipient), 500);
        assertEq(bounded.tokenSpentToday(address(token)), 0, "alias move uncounted");
    }

    // ------------------------------------------------------------ WETH / native

    function _wethHeldByBounded(uint256 amount) internal returns (IAPWETH weth) {
        weth = new IAPWETH();
        vm.deal(address(this), amount);
        weth.deposit{value: amount}();
        weth.transfer(address(bounded), amount);
        bounded.addTarget(address(weth));
        bounded.addMeteredToken(address(weth), 1 ether); // metered cap 1 ETH/day
    }

    /// Boundary: granted `withdraw` converts 2 ETH of WETH (2x the metered
    /// cap) back to native ETH held by bounded. Neither counter moves;
    /// the assets merely change form, outside both budgets.
    function test_WethWithdrawConvertsToNativeUncounted() public {
        IAPWETH weth = _wethHeldByBounded(3 ether);
        _allowAndGrant(address(weth), IAPWETH.withdraw.selector);
        uint256 ethBefore = address(bounded).balance;

        _execute(address(weth), 0, abi.encodeCall(IAPWETH.withdraw, (2 ether)), 0);

        assertEq(weth.balanceOf(address(bounded)), 1 ether);
        assertEq(address(bounded).balance, ethBefore + 2 ether, "ETH returned");
        assertEq(bounded.tokenSpentToday(address(weth)), 0, "withdraw uncounted");
        assertEq(bounded.dailySpent(), 0, "no native value in the intent");
    }

    /// Boundary: `withdrawTo` sends the unwrapped ETH straight to a third
    /// party — 3 ETH out against a 1 ETH native cap, `dailySpent` stays 0
    /// because the intent itself carried no value.
    function test_WethWithdrawToSendsNativeUncounted() public {
        IAPWETH weth = _wethHeldByBounded(3 ether);
        _allowAndGrant(address(weth), IAPWETH.withdrawTo.selector);

        _execute(
            address(weth),
            0,
            abi.encodeCall(IAPWETH.withdrawTo, (recipient, 3 ether)),
            0
        );

        assertEq(recipient.balance, 3 ether);
        assertEq(weth.balanceOf(address(bounded)), 0);
        assertEq(bounded.dailySpent(), 0, "native outflow uncounted");
        assertEq(bounded.tokenSpentToday(address(weth)), 0);
    }

    /// Boundary: native indirect — a granted `release` on an ETH-holding
    /// contract pays out its own 5 ETH. The native cap only ever sees
    /// `intent.value`, which is 0 here.
    function test_NativeReleaseFromGrantedContractUncounted() public {
        IAPEthVault ethVault = new IAPEthVault();
        vm.deal(address(ethVault), 5 ether);
        _allowAndGrant(address(ethVault), IAPEthVault.release.selector);

        _execute(
            address(ethVault),
            0,
            abi.encodeCall(IAPEthVault.release, (recipient, 5 ether)),
            0
        );

        assertEq(recipient.balance, 5 ether, "5x the native cap paid out");
        assertEq(bounded.dailySpent(), 0, "release uncounted");
        assertEq(bounded.nonce(), 1);
    }

    /// Boundary: a forwarder tops up the intent value from its own
    /// balance. Recipient gets 2.5 ETH; only the 0.5 ETH of intent value
    /// is charged to the native cap.
    function test_NativeForwarderTopUpOnlyIntentValueCounted() public {
        IAPForwarder forwarder = new IAPForwarder(2 ether);
        vm.deal(address(forwarder), 2 ether);
        _allowAndGrant(address(forwarder), IAPForwarder.forwardWithTopUp.selector);

        _execute(
            address(forwarder),
            0.5 ether,
            abi.encodeCall(IAPForwarder.forwardWithTopUp, (recipient)),
            0
        );

        assertEq(recipient.balance, 2.5 ether);
        assertEq(address(forwarder).balance, 0);
        assertEq(bounded.dailySpent(), 0.5 ether, "only intent value counted");
    }

    // ------------------------------------------------------------------- proxy

    /// Boundary: the grant binds (proxy, selector), not the code behind
    /// it. After an implementation swap, the same grant authorises the
    /// new logic, which moves 500 proxy-held tokens uncounted.
    function test_ProxyImplementationSwapKeepsGrantAndMovesTokensUncounted() public {
        IAPToken token = _registeredToken(100);
        IAPProxyImplV1 implV1 = new IAPProxyImplV1();
        IAPProxy proxy = new IAPProxy(address(implV1));
        token.mint(address(proxy), 1_000); // proxy-held holdings
        _allowAndGrant(address(proxy), IAPProxyImplV1.act.selector);

        // Benign implementation: granted call moves nothing.
        _execute(
            address(proxy),
            0,
            abi.encodeCall(IAPProxyImplV1.act, (recipient, 500)),
            0
        );
        assertEq(token.balanceOf(recipient), 0, "V1 act is a no-op");

        // Swap the implementation; the grant is untouched and still live.
        IAPProxyImplV2 implV2 = new IAPProxyImplV2(address(token));
        proxy.upgradeTo(address(implV2));
        assertEq(proxy.implementation(), address(implV2));
        assertTrue(
            bounded.allowedSelectors(address(proxy), IAPProxyImplV2.act.selector),
            "grant survived the upgrade"
        );

        _execute(
            address(proxy),
            0,
            abi.encodeCall(IAPProxyImplV2.act, (recipient, 500)),
            1
        );

        assertEq(token.balanceOf(recipient), 500, "new logic moved proxy funds");
        assertEq(token.balanceOf(address(proxy)), 500);
        assertEq(bounded.tokenSpentToday(address(token)), 0, "proxy move uncounted");
        assertEq(bounded.nonce(), 2);
    }

    // --------------------------------------------------------- negative control

    /// Negative control: allowlisted target + live allowance, but NO
    /// selector grant — the indirect pull is refused and nothing changes.
    /// Granting the selector is exactly what opens the path (same nonce).
    function test_NoGrantWrapperPullRevertsAndLeavesStateUntouched() public {
        IAPToken token = _registeredToken(100);
        IAPWrapper wrapper = new IAPWrapper();
        _preExistingAllowance(token, address(wrapper), 500);
        bounded.addTarget(address(wrapper)); // allowlisted, but no grant
        bytes memory data =
            abi.encodeCall(IAPWrapper.pull, (address(token), recipient, 500));

        _expectExecuteRevert(
            address(wrapper),
            0,
            data,
            0,
            Pattern2_BoundedAutonomy.SelectorNotAllowed.selector
        );
        assertEq(token.balanceOf(recipient), 0);
        assertEq(token.balanceOf(address(bounded)), 1_000);
        assertEq(token.allowance(address(bounded), address(wrapper)), 500, "allowance intact");
        assertEq(bounded.tokenSpentToday(address(token)), 0);
        assertEq(bounded.nonce(), 0, "refusal consumes no nonce");

        bounded.setSelectorAllowed(address(wrapper), IAPWrapper.pull.selector, true);
        _execute(address(wrapper), 0, data, 0);
        assertEq(token.balanceOf(recipient), 500, "grant is what opened the path");
    }

    /// Negative control: granted selector but NO allowance — the inner
    /// pull fails, `execute` reverts `CallFailed`, and nonce/counters/
    /// balances all roll back.
    function test_GrantedWrapperWithoutAllowanceRevertsAndRollsBack() public {
        IAPToken token = _registeredToken(100);
        IAPWrapper wrapper = new IAPWrapper();
        _allowAndGrant(address(wrapper), IAPWrapper.pull.selector);
        assertEq(token.allowance(address(bounded), address(wrapper)), 0, "no allowance");

        _expectExecuteRevert(
            address(wrapper),
            0,
            abi.encodeCall(IAPWrapper.pull, (address(token), recipient, 500)),
            0,
            Pattern1_PlannerExecutor.CallFailed.selector
        );

        assertEq(token.balanceOf(recipient), 0);
        assertEq(token.balanceOf(address(bounded)), 1_000);
        assertEq(bounded.tokenSpentToday(address(token)), 0);
        assertEq(bounded.dailySpent(), 0);
        assertEq(bounded.nonce(), 0, "failed call consumes no nonce");
    }

    /// Negative control: a partial indirect move followed by a revert
    /// rolls back completely — allowance restored, balances unchanged,
    /// no nonce or counter consumed. Indirect does not mean unatomic.
    function test_PartialIndirectMoveThenRevertRollsBackEverything() public {
        IAPToken token = _registeredToken(100);
        IAPWrapper wrapper = new IAPWrapper();
        _preExistingAllowance(token, address(wrapper), 500);
        _allowAndGrant(address(wrapper), IAPWrapper.pullThenRevert.selector);

        _expectExecuteRevert(
            address(wrapper),
            0,
            abi.encodeCall(
                IAPWrapper.pullThenRevert, (address(token), recipient, 500)
            ),
            0,
            Pattern1_PlannerExecutor.CallFailed.selector
        );

        assertEq(token.balanceOf(recipient), 0, "partial move rolled back");
        assertEq(token.balanceOf(address(bounded)), 1_000);
        assertEq(token.allowance(address(bounded), address(wrapper)), 500, "allowance restored");
        assertEq(bounded.tokenSpentToday(address(token)), 0);
        assertEq(bounded.dailySpent(), 0);
        assertEq(bounded.nonce(), 0);
    }

    /// Boundary + control: removing the target stops the granted indirect
    /// call, but does nothing to a direct allowance held by someone else.
    /// Target/selector administration and token allowances are separate
    /// planes; both must be managed.
    function test_RemovingTargetStopsGrantedCallButNotDirectAllowancePull() public {
        IAPToken token = _registeredToken(100);
        IAPWrapper wrapper = new IAPWrapper();
        _preExistingAllowance(token, address(wrapper), 500);
        _preExistingAllowance(token, spender, 500);
        _allowAndGrant(address(wrapper), IAPWrapper.pull.selector);

        bounded.removeTarget(address(wrapper));
        _expectExecuteRevert(
            address(wrapper),
            0,
            abi.encodeCall(IAPWrapper.pull, (address(token), recipient, 500)),
            0,
            Pattern2_BoundedAutonomy.TargetNotAllowed.selector
        );
        assertEq(token.balanceOf(recipient), 0, "granted path closed");

        vm.prank(spender);
        token.transferFrom(address(bounded), recipient, 500);
        assertEq(token.balanceOf(recipient), 500, "direct allowance still live");
        assertEq(bounded.tokenSpentToday(address(token)), 0);
        assertEq(bounded.nonce(), 0);
    }
}
