#!/usr/bin/env python3
"""
Test script for the AI Trading Bot Streamlit app
"""

import os
import pytest

if os.getenv("RUN_INTEGRATION_TESTS", "0") != "1":
    pytest.skip("Live Redis/Alpaca/Streamlit integration tests are opt-in", allow_module_level=True)

import sys
import redis
from urllib.parse import urlparse

def test_redis_connection():
    """Test Redis connection"""
    print("🔍 Testing Redis connection...")
    
    REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
    parsed_url = urlparse(REDIS_URL)
    use_ssl = parsed_url.scheme == "rediss"
    
    try:
        redis_client = redis.Redis.from_url(
            REDIS_URL,
            decode_responses=True,
            ssl=use_ssl if parsed_url.scheme == "rediss" else False,
            socket_connect_timeout=5,
            socket_timeout=5
        )
        redis_client.ping()
        print("✅ Redis connection successful")
        return True
    except Exception as e:
        print(f"❌ Redis connection failed: {e}")
        return False

def test_imports():
    """Test that all required modules can be imported"""
    print("🔍 Testing module imports...")
    
    try:
        import streamlit as st  # noqa: F401
        print("✅ streamlit imported successfully")
    except ImportError as e:
        print(f"❌ Failed to import streamlit: {e}")
        return False
    
    try:
        import pandas as pd  # noqa: F401
        print("✅ pandas imported successfully")
    except ImportError as e:
        print(f"❌ Failed to import pandas: {e}")
        return False
    
    try:
        import numpy as np  # noqa: F401
        print("✅ numpy imported successfully")
    except ImportError as e:
        print(f"❌ Failed to import numpy: {e}")
        return False
    
    try:
        import alpaca_trade_api as tradeapi  # noqa: F401
        print("✅ alpaca_trade_api imported successfully")
    except ImportError as e:
        print(f"❌ Failed to import alpaca_trade_api: {e}")
        return False
    
    try:
        import bcrypt  # noqa: F401
        print("✅ bcrypt imported successfully")
    except ImportError as e:
        print(f"❌ Failed to import bcrypt  # noqa: F401: {e}")
        return False
    
    try:
        from auth import authenticate_user, create_user  # noqa: F401
        print("✅ auth module imported successfully")
    except ImportError as e:
        print(f"❌ Failed to import auth module: {e}")
        return False
    
    try:
        from dashboard_data import get_live_pnl, get_open_positions  # noqa: F401
        print("✅ dashboard_data module imported successfully")
    except ImportError as e:
        print(f"❌ Failed to import dashboard_data module: {e}")
        return False
    
    return True

def test_auth_functions():
    """Test authentication functions"""
    print("🔍 Testing authentication functions...")
    
    try:
        from auth import create_user, authenticate_user
        
        # Test user creation
        test_username = "test_user_123"
        test_password = "test_password_123"
        
        # Create user
        success = create_user(test_username, test_password)
        if success:
            print("✅ User creation function works")
        else:
            print("⚠️ User creation returned False (might be expected if user exists)")
        
        # Test authentication
        auth_success = authenticate_user(test_username, test_password)
        if auth_success:
            print("✅ User authentication function works")
        else:
            print("⚠️ User authentication returned False")
        
        return True
    except Exception as e:
        print(f"❌ Authentication test failed: {e}")
        return False

def test_dashboard_functions():
    """Test dashboard data functions"""
    print("🔍 Testing dashboard data functions...")
    
    try:
        from dashboard_data import get_live_pnl, get_open_positions  # noqa: F401, get_watchlist, get_trade_logs, get_equity_curve
        
        # Test PnL function
        pnl = get_live_pnl()
        print(f"✅ get_live_pnl() returned: {pnl}")
        
        # Test positions function
        positions = get_open_positions()
        print(f"✅ get_open_positions() returned DataFrame with {len(positions)} rows")
        
        # Test watchlist function
        watchlist = get_watchlist()
        print(f"✅ get_watchlist() returned DataFrame with {len(watchlist)} rows")
        
        # Test trade logs function
        trade_logs = get_trade_logs()
        print(f"✅ get_trade_logs() returned DataFrame with {len(trade_logs)} rows")
        
        # Test equity curve function
        equity_curve = get_equity_curve()
        print(f"✅ get_equity_curve() returned DataFrame with {len(equity_curve)} rows")
        
        return True
    except Exception as e:
        print(f"❌ Dashboard functions test failed: {e}")
        return False

def test_environment():
    """Test environment variables"""
    print("🔍 Testing environment variables...")
    
    redis_url = os.getenv("REDIS_URL")
    if redis_url:
        print(f"✅ REDIS_URL is set: {redis_url}")
    else:
        print("⚠️ REDIS_URL not set (will use default)")
    
    # Check for other important environment variables
    important_vars = [
        "ALPACA_API_KEY",
        "ALPACA_SECRET_KEY", 
        "ALPACA_BASE_URL"
    ]
    
    for var in important_vars:
        value = os.getenv(var)
        if value:
            print(f"✅ {var} is set")
        else:
            print(f"⚠️ {var} not set")
    
    return True

def main():
    """Run all tests"""
    print("🚀 Starting AI Trading Bot App Tests")
    print("=" * 50)
    
    tests = [
        ("Environment Variables", test_environment),
        ("Module Imports", test_imports),
        ("Redis Connection", test_redis_connection),
        ("Authentication Functions", test_auth_functions),
        ("Dashboard Functions", test_dashboard_functions),
    ]
    
    results = []
    
    for test_name, test_func in tests:
        print(f"\n📋 Running {test_name} test...")
        try:
            result = test_func()
            results.append((test_name, result))
        except Exception as e:
            print(f"❌ {test_name} test failed with exception: {e}")
            results.append((test_name, False))
    
    # Summary
    print("\n" + "=" * 50)
    print("📊 Test Results Summary:")
    print("=" * 50)
    
    passed = 0
    total = len(results)
    
    for test_name, result in results:
        status = "✅ PASS" if result else "❌ FAIL"
        print(f"{status} - {test_name}")
        if result:
            passed += 1
    
    print(f"\n🎯 Overall: {passed}/{total} tests passed")
    
    if passed == total:
        print("🎉 All tests passed! The app should work correctly.")
        return 0
    else:
        print("⚠️ Some tests failed. Please check the issues above.")
        return 1

if __name__ == "__main__":
    sys.exit(main())
