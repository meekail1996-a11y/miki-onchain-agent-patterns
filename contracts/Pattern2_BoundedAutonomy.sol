// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "./Pattern1_PlannerExecutor.sol";
import "@openzeppelin/contracts/utils/ReentrancyGuard.sol";

contract Pattern2_BoundedAutonomy is Pattern1_PlannerExecutor, ReentrancyGuard {
    error TargetNotAllowed();
    error SpendingCapExceeded();
    error ContractPaused();
    error InvalidTarget();
    error NotAdmin();

    // Selector policy (Mission 6). Default-deny: an allowlisted target alone no
    // longer authorizes arbitrary calldata.
    error SelectorNotAllowed();
    error SelectorHardDenied();
    error MalformedCalldata();

    // M3 metered-token path
    error TokenNotRegistered();
    error TokenCallForbidden();
    error MalformedTokenCall();
    error TokenCapExceeded();
    error TokenCapBelowSpent();
    error InvalidToken();
    error TokenTransferFailed();

    // The four selectors that can create or spend an allowance.
    bytes4 private constant TRANSFER_SELECTOR = 0xa9059cbb; // transfer(address,uint256)
    bytes4 private constant TRANSFER_FROM_SELECTOR = 0x23b872dd; // transferFrom(address,address,uint256)
    bytes4 private constant APPROVE_SELECTOR = 0x095ea7b3; // approve(address,uint256)
    bytes4 private constant INCREASE_ALLOWANCE_SELECTOR = 0x39509351; // increaseAllowance(address,uint256)
    // The remaining allowance / operator selectors. They were reachable through the
    // generic path before the selector policy; they are hard-denied now.
    bytes4 private constant DECREASE_ALLOWANCE_SELECTOR = 0xa457c2d7; // decreaseAllowance(address,uint256)
    bytes4 private constant SET_APPROVAL_FOR_ALL_SELECTOR = 0xa22cb465; // setApprovalForAll(address,bool)
    // Mission 6.2: generic multi-step / authorization paths. A granted selector
    // must never be a batch, delegatecall-style, permit or operator surface:
    // one such call can hide many economic effects behind one selector check
    // (Mission 6.1: multicall created an allowance and moved 500 tokens, 5x the
    // cap, uncounted). These are non-grantable, even by the admin. This list
    // cannot enumerate unknown equivalent selectors on arbitrary contracts;
    // the guarantee is default-deny plus these known dangerous surfaces.
    bytes4 private constant MULTICALL_SELECTOR = 0xac9650d8; // multicall(bytes[])
    bytes4 private constant MULTICALL_DEADLINE_SELECTOR = 0x5ae401dc; // multicall(uint256,bytes[])
    bytes4 private constant MULTICALL_BLOCKHASH_SELECTOR = 0x1f0464d1; // multicall(bytes32,bytes[])
    bytes4 private constant AGGREGATE_SELECTOR = 0x252dba42; // aggregate((address,bytes)[])
    bytes4 private constant AGGREGATE3_SELECTOR = 0x82ad56cb; // aggregate3((address,bool,bytes)[])
    bytes4 private constant AGGREGATE3_VALUE_SELECTOR = 0x174dea71; // aggregate3Value((address,bool,uint256,bytes)[])
    bytes4 private constant TRY_AGGREGATE_SELECTOR = 0xbce38bd7; // tryAggregate(bool,(address,bytes)[])
    bytes4 private constant BLOCK_AND_AGGREGATE_SELECTOR = 0xc3077fa9; // blockAndAggregate((address,bytes)[])
    bytes4 private constant TRY_BLOCK_AND_AGGREGATE_SELECTOR = 0x399542e9; // tryBlockAndAggregate(bool,(address,bytes)[])
    bytes4 private constant BATCH_SELECTOR = 0x1e897afb; // batch(bytes[])
    bytes4 private constant BATCH_CALL_SELECTOR = 0x68be3cf2; // batchCall(bytes[])
    bytes4 private constant EXECUTE_GENERIC_SELECTOR = 0xb61d27f6; // execute(address,uint256,bytes)
    bytes4 private constant EXECUTE_GENERIC2_SELECTOR = 0x1cff79cd; // execute(address,bytes)
    bytes4 private constant FORWARD_SELECTOR = 0x6fadcf72; // forward(address,bytes)
    bytes4 private constant PERMIT_SELECTOR = 0xd505accf; // permit(address,address,uint256,uint256,uint8,bytes32,bytes32)
    bytes4 private constant PERMIT_DAI_SELECTOR = 0x8fcbaf0c; // permit(address,address,uint256,uint256,bool,uint8,bytes32,bytes32)
    bytes4 private constant SAFE_TRANSFER_FROM_SELECTOR = 0x42842e0e; // safeTransferFrom(address,address,uint256)
    bytes4 private constant SAFE_TRANSFER_FROM_DATA_SELECTOR = 0xb88d4fde; // safeTransferFrom(address,address,uint256,bytes)
    bytes4 private constant TRANSFER_AND_CALL_SELECTOR = 0x4000aea0; // transferAndCall(address,uint256,bytes)
    bytes4 private constant AUTHORIZE_OPERATOR_SELECTOR = 0x959b8c3f; // authorizeOperator(address)
    bytes4 private constant ERC777_SEND_SELECTOR = 0x9bd9bbc6; // send(address,uint256,bytes)
    bytes4 private constant OPERATOR_SEND_SELECTOR = 0x62ad1b83; // operatorSend(address,address,uint256,bytes,bytes)
    bytes4 private constant ERC1155_SAFE_TRANSFER_SELECTOR = 0xf242432a; // safeTransferFrom(address,address,uint256,uint256,bytes)
    bytes4 private constant ERC1155_SAFE_BATCH_SELECTOR = 0x2eb2c2d6; // safeBatchTransferFrom(address,address,uint256[],uint256[],bytes)

    /// @notice Sentinel selector for empty calldata (a plain native-value call).
    /// @dev `bytes4(0)` is grantable, but only for `data.length == 0`. A non-empty
    /// payload whose first four bytes are zero is not empty calldata and is refused,
    /// so the sentinel cannot be used to reach a target's fallback.
    bytes4 public constant NATIVE_SELECTOR = bytes4(0);

    address public immutable admin;
    uint256 public spendingCapPerDay;
    uint256 public dailySpent;
    uint256 public lastSpendingResetDay;
    bool public paused;

    mapping(address => bool) public allowedTargets;

    /// @notice Per-target selector grants: `allowedSelectors[target][selector]`.
    /// @dev Both gates must pass for a generic call: the target must be allowlisted
    /// AND the exact selector granted for that target. A grant for one target says
    /// nothing about any other, and granting a selector never allowlists a target.
    /// Removing a target does not clear its selector grants (there is no enumeration
    /// to clear them with), so re-adding a target revives its previous grants; revoke
    /// selectors explicitly with `setSelectorAllowed(target, selector, false)`.
    /// The policy checks the selector only, never the arguments: a granted selector
    /// can be called with any arguments and any native value within the daily cap,
    /// and whatever that call does internally (nested calls included) is outside
    /// this policy. Granting a dangerous selector is an admin decision with the
    /// same weight as allowlisting the target was before.
    mapping(address => mapping(bytes4 => bool)) public allowedSelectors;

    // Metered tokens. The array is the published, append-only registry: there is no
    // removal function, and `setTokenCap(token, 0)` is how a token is stopped.
    address[] public meteredTokens;
    mapping(address => bool) public meteredTokenKnown;
    mapping(address => uint256) public tokenCapPerDay;
    mapping(address => uint256) public tokenSpentToday;
    mapping(address => uint256) public lastTokenResetDay;

    event TargetAdded(address indexed target);
    event TargetRemoved(address indexed target);
    event SelectorAllowedUpdated(address indexed target, bytes4 indexed selector, bool allowed);
    event SpendingCapUpdated(uint256 newCap);
    event SpendingRecorded(uint256 amount, uint256 dailySpent);
    event EmergencyStop(bool status);
    event MeteredTokenAdded(address indexed token, uint256 capPerDay);
    event TokenCapUpdated(address indexed token, uint256 newCap);
    event TokenTransferRecorded(
        address indexed token,
        address indexed to,
        uint256 amount,
        uint256 spentToday
    );

    modifier onlyAdmin() {
        if (msg.sender != admin) revert NotAdmin();
        _;
    }

    // Constructor: (signer, spendingCap) - admin is msg.sender
    constructor(
        address _agentSigner,
        uint256 _spendingCapPerDay
    ) Pattern1_PlannerExecutor(_agentSigner) {
        admin = msg.sender;
        spendingCapPerDay = _spendingCapPerDay;
        lastSpendingResetDay = block.timestamp / 1 days;
    }

    function addTarget(address target) external onlyAdmin {
        if (target == address(0)) revert InvalidTarget();
        allowedTargets[target] = true;
        emit TargetAdded(target);
    }

    function removeTarget(address target) external onlyAdmin {
        allowedTargets[target] = false;
        emit TargetRemoved(target);
    }

    /// @notice Grant or revoke one selector on one target.
    /// @dev Hard-denied selectors can never be granted, not even by the admin:
    /// `approve`, `transferFrom`, `increaseAllowance`, `decreaseAllowance` and
    /// `setApprovalForAll` would create or spend an allowance outside every cap,
    /// and `transfer` is metered-only, so a generic grant for it would be a way
    /// around the per-token cap. Revoking (`allowed == false`) a hard-denied
    /// selector is allowed and is a no-op, so cleanup never needs a special case.
    /// Granting does not require the target to be allowlisted yet (pre-provisioning
    /// is harmless: execution checks the target gate first), and it never
    /// allowlists the target by itself.
    /// Use `NATIVE_SELECTOR` (`bytes4(0)`) to permit empty-calldata native calls.
    function setSelectorAllowed(address target, bytes4 selector, bool allowed) external onlyAdmin {
        if (target == address(0)) revert InvalidTarget();
        if (allowed && _isHardDeniedSelector(selector)) revert SelectorHardDenied();
        allowedSelectors[target][selector] = allowed;
        emit SelectorAllowedUpdated(target, selector, allowed);
    }

    function setSpendingCap(uint256 _newCap) external onlyAdmin {
        spendingCapPerDay = _newCap;
        emit SpendingCapUpdated(_newCap);
    }

    function emergencyStop(bool stopped) external onlyAdmin {
        paused = stopped;
        emit EmergencyStop(stopped);
    }

    /// @notice Append a token to the metered registry. The registry only grows.
    /// @dev The token must already be an allowlisted target, so registration never grants
    /// reach on its own. Re-adding a known token is idempotent and updates its cap.
    function addMeteredToken(address token, uint256 capPerDay) external onlyAdmin {
        if (token == address(0) || token.code.length == 0) revert InvalidToken();
        if (!allowedTargets[token]) revert TargetNotAllowed();

        if (!meteredTokenKnown[token]) {
            meteredTokenKnown[token] = true;
            meteredTokens.push(token);
            lastTokenResetDay[token] = block.timestamp / 1 days;
        }
        uint256 spentToday = block.timestamp / 1 days > lastTokenResetDay[token]
            ? 0
            : tokenSpentToday[token];

        if (capPerDay != 0 && capPerDay < spentToday) {
            revert TokenCapBelowSpent();
        }
        tokenCapPerDay[token] = capPerDay;
        emit MeteredTokenAdded(token, capPerDay);
    }

    /// @notice Stop a token with a zero cap, or change its budget.
    /// @dev A positive cap below what the token has already spent today is refused, so
    /// `tokenSpentToday <= tokenCapPerDay` holds for every non-zero cap at every moment.
    function setTokenCap(address token, uint256 cap) external onlyAdmin {
        if (!meteredTokenKnown[token]) revert TokenNotRegistered();

        uint256 spentToday = block.timestamp / 1 days > lastTokenResetDay[token]
            ? 0
            : tokenSpentToday[token];

        if (cap != 0 && cap < spentToday) revert TokenCapBelowSpent();

        tokenCapPerDay[token] = cap;
        emit TokenCapUpdated(token, cap);
    }

    /// @notice How many tokens the registry holds. The list is never shortened.
    function meteredTokenCount() external view returns (uint256) {
        return meteredTokens.length;
    }

    // Override execute - must match Pattern1 visibility (public) and data location (memory)
    //
    // Gate order: pause, target allowlist, calldata shape, metered/hard-denied
    // token selectors, per-target selector grant, then the native daily cap.
    // Every refusal before the cap accounting leaves nonce and counters untouched.
    function execute(Intent memory intent, bytes memory signature) public override nonReentrant {
        if (paused) revert ContractPaused();
        if (!allowedTargets[intent.target]) revert TargetNotAllowed();

        // 1-3 bytes cannot carry a selector. Refused as malformed rather than
        // treated as native (empty) or as a truncated selector.
        if (intent.data.length != 0 && intent.data.length < 4) {
            revert MalformedCalldata();
        }

        bytes4 selector = _selectorOf(intent.data);

        // transfer / transferFrom / approve / increaseAllowance keep their existing
        // metered-path behaviour and errors (TokenCallForbidden for the three
        // allowance selectors, the per-token cap for transfer).
        if (_isMeteredSelector(selector)) {
            _executeMeteredTransfer(intent, signature, selector);
            return;
        }

        // Defense in depth: these can never be granted, and are refused here even
        // if the mapping somehow held a grant for them.
        if (_isHardDeniedSelector(selector)) revert SelectorNotAllowed();

        // Non-empty calldata with a zero selector is a fallback call, not a native
        // transfer, and must not ride on the NATIVE_SELECTOR grant.
        if (intent.data.length != 0 && selector == NATIVE_SELECTOR) {
            revert SelectorNotAllowed();
        }

        if (!allowedSelectors[intent.target][selector]) {
            revert SelectorNotAllowed();
        }

        uint256 currentDay = block.timestamp / 1 days;
        if (currentDay > lastSpendingResetDay) {
            dailySpent = 0;
            lastSpendingResetDay = currentDay;
        }

        if (dailySpent + intent.value > spendingCapPerDay) {
            revert SpendingCapExceeded();
        }

        dailySpent += intent.value;
        emit SpendingRecorded(intent.value, dailySpent);

        // Delegate to Pattern1
        super.execute(intent, signature);
    }

    /// @notice The metered path: a direct, standard ERC-20 `transfer` out of the executor,
    /// charged against that token's own daily cap before the call is made.
    /// @dev Fail-closed by construction. Only `transfer` is accepted; `approve`,
    /// `increaseAllowance` and `transferFrom` are refused on the target, so this path cannot
    /// create an allowance or spend one. An allowance that already exists at activation time
    /// is a migration prerequisite, not something this path observes.
    function _executeMeteredTransfer(
        Intent memory intent,
        bytes memory signature,
        bytes4 selector
    ) private {
        if (intent.value != 0) revert TokenCallForbidden();
        if (selector != TRANSFER_SELECTOR) revert TokenCallForbidden();
        if (!meteredTokenKnown[intent.target]) revert TokenNotRegistered();
        if (intent.data.length != 68) revert MalformedTokenCall();

        bytes memory payload = intent.data;
        address to;
        uint256 amount;
        assembly {
            to := and(mload(add(payload, 36)), 0xffffffffffffffffffffffffffffffffffffffff)
            amount := mload(add(payload, 68))
        }

        _consumeIntent(intent, signature);

        address token = intent.target;
        _rollTokenDay(token);

        if (tokenSpentToday[token] + amount > tokenCapPerDay[token]) {
            revert TokenCapExceeded();
        }

        tokenSpentToday[token] += amount;
        emit TokenTransferRecorded(token, to, amount, tokenSpentToday[token]);

        (bool ok, bytes memory returndata) = token.call(payload);
        if (!ok || returndata.length != 32) revert TokenTransferFailed();

        uint256 returned;
        assembly {
            returned := mload(add(returndata, 32))
        }
        if (returned != 1) revert TokenTransferFailed();
    }

    /// @dev Deliberately duplicated from Pattern 1 rather than carved out of it. Pattern 1 is
    /// the reference the other patterns inherit, and its `_executeIntent` discards the
    /// callee's return value, which this path has to read. Two tests pin the equivalence of
    /// the deadline and nonce rules on both paths.
    function _consumeIntent(Intent memory intent, bytes memory signature) private {
        if (block.timestamp > intent.deadline) revert IntentExpired();
        if (intent.nonce != nonce) revert InvalidNonce();

        _verifyIntentSignature(intent, signature);

        nonce++;

        emit IntentExecuted(intent.target, intent.value, intent.nonce);
    }

    function _rollTokenDay(address token) private {
        uint256 currentDay = block.timestamp / 1 days;
        if (currentDay > lastTokenResetDay[token]) {
            tokenSpentToday[token] = 0;
            lastTokenResetDay[token] = currentDay;
        }
    }

    function _selectorOf(bytes memory data) private pure returns (bytes4 selector) {
        if (data.length < 4) return selector;
        assembly {
            selector := mload(add(data, 32))
        }
    }

    function _isMeteredSelector(bytes4 selector) private pure returns (bool) {
        return
            selector == TRANSFER_SELECTOR ||
            selector == TRANSFER_FROM_SELECTOR ||
            selector == APPROVE_SELECTOR ||
            selector == INCREASE_ALLOWANCE_SELECTOR;
    }

    /// @dev Selectors that can never be granted for the generic path. `transfer`
    /// is included because it is metered-only; the rest create, grow, shrink or
    /// spend allowances / operator approvals outside every cap in this contract.
    /// Note this list is about the direct call only: a granted selector on some
    /// other contract can still call these internally (nested-call risk), and
    /// Signature-based authorizations (ERC-2612/DAI `permit`) and generic
    /// multi-step paths are hard-denied too (Mission 6.2/6.3).
    /// @notice Whether a selector can never be granted (admin included).
    function isHardDeniedSelector(bytes4 selector) external pure returns (bool) {
        return _isHardDeniedSelector(selector);
    }

    function _isHardDeniedSelector(bytes4 selector) private pure returns (bool) {
        return
            selector == TRANSFER_SELECTOR ||
            selector == TRANSFER_FROM_SELECTOR ||
            selector == APPROVE_SELECTOR ||
            selector == INCREASE_ALLOWANCE_SELECTOR ||
            selector == DECREASE_ALLOWANCE_SELECTOR ||
            selector == SET_APPROVAL_FOR_ALL_SELECTOR ||
            selector == MULTICALL_SELECTOR ||
            selector == MULTICALL_DEADLINE_SELECTOR ||
            selector == MULTICALL_BLOCKHASH_SELECTOR ||
            selector == AGGREGATE_SELECTOR ||
            selector == AGGREGATE3_SELECTOR ||
            selector == AGGREGATE3_VALUE_SELECTOR ||
            selector == TRY_AGGREGATE_SELECTOR ||
            selector == BLOCK_AND_AGGREGATE_SELECTOR ||
            selector == TRY_BLOCK_AND_AGGREGATE_SELECTOR ||
            selector == BATCH_SELECTOR ||
            selector == BATCH_CALL_SELECTOR ||
            selector == EXECUTE_GENERIC_SELECTOR ||
            selector == EXECUTE_GENERIC2_SELECTOR ||
            selector == FORWARD_SELECTOR ||
            selector == PERMIT_SELECTOR ||
            selector == PERMIT_DAI_SELECTOR ||
            selector == SAFE_TRANSFER_FROM_SELECTOR ||
            selector == SAFE_TRANSFER_FROM_DATA_SELECTOR ||
            selector == TRANSFER_AND_CALL_SELECTOR ||
            selector == AUTHORIZE_OPERATOR_SELECTOR ||
            selector == ERC777_SEND_SELECTOR ||
            selector == OPERATOR_SEND_SELECTOR ||
            selector == ERC1155_SAFE_TRANSFER_SELECTOR ||
            selector == ERC1155_SAFE_BATCH_SELECTOR;
    }
}
