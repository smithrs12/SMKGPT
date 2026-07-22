# Subscription Setup Guide

## Overview

The DayTrader AI bot requires specific Alpaca subscriptions to function properly. This guide explains what you need and how to set it up.

## Required Subscriptions

### 1. Alpaca SIP Subscription
**What it is:** Real-time market data access
**Why needed:** The bot requires live market data to make trading decisions
**Cost:** Free tier available with limitations

**Setup:**
1. Go to [Alpaca Markets](https://alpaca.markets/)
2. Create an account (free)
3. Navigate to Market Data section
4. Subscribe to SIP (Securities Information Processor) data
5. Note: Free tier has rate limits but sufficient for basic trading

### 2. Alpaca Trading Account
**What it is:** Paper or live trading account
**Why needed:** To execute trades
**Cost:** Free for paper trading

**Setup:**
1. Use your existing Alpaca account
2. Paper trading is recommended for testing
3. Live trading requires additional verification

### 3. API Credentials
**What it is:** API key and secret for programmatic access
**Why needed:** The bot needs to connect to your Alpaca account
**Cost:** Free

**Setup:**
1. Log into your Alpaca account
2. Go to API Keys section
3. Generate new API key and secret
4. Use paper trading keys for testing

## Common Issues

### "SIP Subscription Required" Error
**Cause:** Your Alpaca account doesn't have SIP data access
**Solution:** 
1. Check your Alpaca subscription level
2. Upgrade to a plan that includes SIP data
3. Contact Alpaca support if needed

### "403 Permission Denied" Error
**Cause:** API credentials don't have proper permissions
**Solution:**
1. Verify your API key and secret are correct
2. Ensure your account is approved for trading
3. Check if you're using the correct base URL (paper vs live)

### "No API Credentials" Error
**Cause:** API keys not provided in the app
**Solution:**
1. Enter your API key and secret in the sidebar
2. Select the correct base URL (paper or live)
3. Click "Start Bot" after entering credentials

## Demo Mode

When subscription requirements are not met, the app runs in **Demo Mode**:

**What you can do:**
- Browse the dashboard interface
- View sample data and charts
- Configure settings
- Learn about the bot's features

**What's disabled:**
- Live trading execution
- Real-time market data
- Actual position management

## Getting Help

1. **Alpaca Support:** [support.alpaca.markets](https://support.alpaca.markets/)
2. **Documentation:** [alpaca.markets/docs](https://alpaca.markets/docs/)
3. **Community:** [Alpaca Discord](https://discord.gg/alpaca)

## Cost Breakdown

| Service | Cost | Notes |
|---------|------|-------|
| Alpaca Account | Free | Basic account |
| SIP Data | Free tier available | Rate limited |
| Paper Trading | Free | Unlimited |
| Live Trading | Free | Commission-free |

**Total estimated cost: $0/month for basic usage**
