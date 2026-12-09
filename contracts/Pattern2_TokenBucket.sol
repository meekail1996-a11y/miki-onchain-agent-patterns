// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "./Pattern1_PlannerExecutor.sol";
import "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import "@openzeppelin/contracts/utils/math/Math.sol";

/// @notice Pattern 2 with independent native and ERC-20 Token Bucket controls.
/// @dev This is a new, unaudited implementation. It does not replace or upgrade
///      an already deployed Pattern2_BoundedAutonomy instance.
contract Pattern2_TokenBucket is Pattern1_PlannerExecutor, ReentrancyGuard {
    using Math for uint256;

    error TargetNotAllowed();
    error ContractPaused();
    error InvalidTarget();
    error NotAdmin();
    error InvalidBucketConfig();
    error PerTxCapExceeded();
    error RateLimitExceeded();
    error ZeroAmount();
    error TokenNotRegistered();
    error TokenCallForbidden();
    error MalformedTokenCall();
    error InvalidToken();
    error TokenTransferFailed();

    bytes4 private constant TRANSFER_SELECTOR = 0xa9059cbb;
    bytes4 private constant TRANSFER_FROM_SELECTOR = 0x23b872dd;
    bytes4 private constant APPROVE_SELECTOR = 0x095ea7b3;
    bytes4 private constant INCREASE_ALLOWANCE_SELECTOR = 0x39509351;

    struct Bucket {
        uint256 available;
        uint256 lastUpdate;
    }

    struct Limits {
        uint256 capacity;
        uint256 ratePerDay;
        uint256 perTxCap;
    }

    address public immutable admin;
    bool public paused;
    mapping(address => bool) public allowedTargets;

    Limits public nativeLimits;
    Bucket private nativeBucket;

    address[] public meteredTokens;
    mapping(address => bool) public meteredTokenKnown;
    mapping(address => Limits) public tokenLimits;
    mapping(address => Bucket) private tokenBuckets;

    event TargetAdded(address indexed target);
    event TargetRemoved(address indexed target);
    event EmergencyStop(bool status);
    event NativeLimitsUpdated(uint256 capacity, uint256 ratePerDay, uint256 perTxCap);
    event TokenRegistered(address indexed token, uint256 capacity, uint256 ratePerDay, uint256 perTxCap);
    event TokenLimitsUpdated(address indexed token, uint256 capacity, uint256 ratePerDay, uint256 perTxCap);
    event NativeSpendRecorded(uint256 amount, uint256 remaining);
    event TokenSpendRecorded(address indexed token, address indexed to, uint256 amount, uint256 remaining);

    modifier onlyAdmin() {
        if (msg.sender != admin) revert NotAdmin();
        _;
    }

    /// @param capacity_ Maximum stored burst budget.
    /// @param ratePerDay_ Units replenished over 24 hours.
    /// @param perTxCap_ Maximum amount in one execution.
    /// @dev The suggested starting policy is capacity = ratePerDay / 4.
    constructor(
        address agentSigner_,
        uint256 capacity_,
        uint256 ratePerDay_,
        uint256 perTxCap_
    ) Pattern1_PlannerExecutor(agentSigner_) {
        _validateLimits(capacity_, ratePerDay_, perTxCap_);
        admin = msg.sender;
        nativeLimits = Limits(capacity_, ratePerDay_, perTxCap_);
        nativeBucket = Bucket(capacity_, block.timestamp);
    }

    function _validateLimits(uint256 capacity_, uint256 ratePerDay_, uint256 perTxCap_) private pure {
        if (
            capacity_ == 0 ||
            ratePerDay_ == 0 ||
            capacity_ > ratePerDay_ ||
            perTxCap_ == 0 ||
            perTxCap_ > capacity_
        ) revert InvalidBucketConfig();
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

    function emergencyStop(bool stopped) external onlyAdmin {
        paused = stopped;
        emit EmergencyStop(stopped);
    }

    function setNativeLimits(
        uint256 capacity_,
        uint256 ratePerDay_,
        uint256 perTxCap_
    ) external onlyAdmin {
        _validateLimits(capacity_, ratePerDay_, perTxCap_);
        _refill(nativeBucket, nativeLimits.capacity, nativeLimits.ratePerDay);
        if (nativeBucket.available > capacity_) nativeBucket.available = capacity_;
        nativeBucket.lastUpdate = block.timestamp;
        nativeLimits = Limits(capacity_, ratePerDay_, perTxCap_);
        emit NativeLimitsUpdated(capacity_, ratePerDay_, perTxCap_);
    }

    function addMeteredToken(
        address token,
        uint256 capacity_,
        uint256 ratePerDay_,
        uint256 perTxCap_
    ) external onlyAdmin {
        if (token == address(0) || token.code.length == 0) revert InvalidToken();
        if (!allowedTargets[token]) revert TargetNotAllowed();
        _validateLimits(capacity_, ratePerDay_, perTxCap_);

        if (!meteredTokenKnown[token]) {
            meteredTokenKnown[token] = true;
            meteredTokens.push(token);
            tokenBuckets[token] = Bucket(capacity_, block.timestamp);
            tokenLimits[token] = Limits(capacity_, ratePerDay_, perTxCap_);
            emit TokenRegistered(token, capacity_, ratePerDay_, perTxCap_);
            return;
        }

        _setTokenLimits(token, capacity_, ratePerDay_, perTxCap_);
    }

    function setTokenLimits(
        address token,
        uint256 capacity_,
        uint256 ratePerDay_,
        uint256 perTxCap_
    ) external onlyAdmin {
        if (!meteredTokenKnown[token]) revert TokenNotRegistered();
        _validateLimits(capacity_, ratePerDay_, perTxCap_);
        _setTokenLimits(token, capacity_, ratePerDay_, perTxCap_);
    }

    function _setTokenLimits(
        address token,
        uint256 capacity_,
        uint256 ratePerDay_,
        uint256 perTxCap_
    ) private {
        Limits storage limits = tokenLimits[token];
        Bucket storage bucket = tokenBuckets[token];

        _refill(bucket, limits.capacity, limits.ratePerDay);
        if (bucket.available > capacity_) bucket.available = capacity_;
        bucket.lastUpdate = block.timestamp;

        tokenLimits[token] = Limits(capacity_, ratePerDay_, perTxCap_);
        emit TokenLimitsUpdated(token, capacity_, ratePerDay_, perTxCap_);
    }

    function meteredTokenCount() external view returns (uint256) {
        return meteredTokens.length;
    }

    function remainingNative() public view returns (uint256) {
        return _previewAvailable(nativeBucket, nativeLimits);
    }

    function remainingToken(address token) public view returns (uint256) {
        if (!meteredTokenKnown[token]) revert TokenNotRegistered();
        return _previewAvailable(tokenBuckets[token], tokenLimits[token]);
    }

    function execute(Intent memory intent, bytes memory signature) public override nonReentrant {
        if (paused) revert ContractPaused();
        if (!allowedTargets[intent.target]) revert TargetNotAllowed();

        bytes4 selector = _selectorOf(intent.data);
        if (_isMeteredSelector(selector)) {
            _executeMeteredTransfer(intent, signature, selector);
            return;
        }

        if (intent.value != 0) {
            uint256 cap = nativeLimits.perTxCap;
            if (intent.value > cap) revert PerTxCapExceeded();

            _refill(nativeBucket, nativeLimits.capacity, nativeLimits.ratePerDay);
            if (intent.value > nativeBucket.available) revert RateLimitExceeded();

            nativeBucket.available -= intent.value;
            emit NativeSpendRecorded(intent.value, nativeBucket.available);
        }

        super.execute(intent, signature);
    }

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

        if (amount == 0) revert ZeroAmount();

        Limits storage limits = tokenLimits[intent.target];
        if (amount > limits.perTxCap) revert PerTxCapExceeded();

        Bucket storage bucket = tokenBuckets[intent.target];
        _refill(bucket, limits.capacity, limits.ratePerDay);
        if (amount > bucket.available) revert RateLimitExceeded();

        // Checks-effects-interactions: account and consume the nonce before token.call.
        bucket.available -= amount;
        _consumeIntent(intent, signature);

        (bool ok, bytes memory returndata) = intent.target.call(payload);
        if (!ok || returndata.length != 32) revert TokenTransferFailed();

        uint256 returned;
        assembly {
            returned := mload(add(returndata, 32))
        }
        if (returned != 1) revert TokenTransferFailed();

        emit TokenSpendRecorded(intent.target, to, amount, bucket.available);
    }

    /// @dev Credits are always rounded down. The timestamp advancement is rounded up
    ///      so the same elapsed fraction cannot be credited again by another call.
    function _refill(Bucket storage bucket, uint256 capacity_, uint256 ratePerDay_) private {
        uint256 elapsed = block.timestamp - bucket.lastUpdate;
        if (elapsed == 0 || ratePerDay_ == 0) return;

        uint256 added = Math.mulDiv(elapsed, ratePerDay_, 1 days);
        if (added == 0) return;

        uint256 room = capacity_ - bucket.available;
        if (added >= room) {
            bucket.available = capacity_;
            bucket.lastUpdate = block.timestamp;
            return;
        }

        bucket.available += added;
        uint256 creditedTime = Math.mulDiv(
            added,
            1 days,
            ratePerDay_,
            Math.Rounding.Ceil
        );
        bucket.lastUpdate += creditedTime;
    }

    function _previewAvailable(Bucket storage bucket, Limits storage limits) private view returns (uint256) {
        uint256 elapsed = block.timestamp - bucket.lastUpdate;
        if (elapsed == 0 || limits.ratePerDay == 0) return bucket.available;

        uint256 added = Math.mulDiv(elapsed, limits.ratePerDay, 1 days);
        uint256 room = limits.capacity - bucket.available;
        if (added >= room) return limits.capacity;
        return bucket.available + added;
    }

    function _consumeIntent(Intent memory intent, bytes memory signature) private {
        if (block.timestamp > intent.deadline) revert IntentExpired();
        if (intent.nonce != nonce) revert InvalidNonce();
        _verifyIntentSignature(intent, signature);
        nonce++;
        emit IntentExecuted(intent.target, intent.value, intent.nonce);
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

    receive() external payable {}
}
